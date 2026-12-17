"""Loopback-only paid comparison on an isolated local control plane."""
import hashlib
import json
import math
import time
import uuid
from pathlib import Path

import httpx
from videoatlas.agent import Agent
from videoatlas.config import load
from videoatlas.files import atomic_json
from videoatlas.paired_eval import ARMS
from videoatlas.worker import Model, Worker


def uid():
    return uuid.uuid4().hex


class NoReuse:
    def run(self, key, payload, ensure, compute, publish):
        ensure()
        publish(compute())
        return False


def dense(repo, owner, course, sources, question):
    vector = repo.query_vector(owner, question)
    sql, args = repo.scope(owner, course, sources)
    with repo.connect() as db:
        rows = db.execute('SELECT body,vector FROM span WHERE ' + sql, args).fetchall()
    ranked = []
    for row in rows:
        candidate = json.loads(row['vector'])
        score = sum(a*b for a,b in zip(vector, candidate, strict=True)) / max(
            1e-12, math.hypot(*vector) * math.hypot(*candidate))
        ranked.append((score, json.loads(row['body'])))
    return [row for _,row in sorted(ranked, key=lambda x: -x[0])[:6]]


class Trial(Worker):
    def reason(self, payload, job, lease):
        if self.arm in ('plan', 'verify'):
            return super().reason(payload, job, lease)
        model = Model(self.settings, lease, self.model_gate, True, self.receipts)
        agent = Agent(self.repo, model, lease, payload, context_policy=self.settings.skill_context_policy)
        question = payload['question']
        hits = (dense(self.raw, *agent.scope(), question) if self.arm == 'rag'
                else self.repo.search(*agent.scope(), question, 6))
        state = dict(question=question, mode='ASK', history=[], rounds=3,
                     seen={r['key']: r for r in hits}, cycle=[], result={})
        state.update(agent.reason(state))
        outcome = agent.verify(state)
        if not outcome['result']:
            raise ValueError(outcome['error'])
        return outcome['result']


def main():
    settings = load()
    settings.control_url = 'http://127.0.0.1:18196'
    settings.local_object_root = Path('.local/paired-control/objects').resolve()
    settings.storage = 'local'
    settings.answer_review_enabled = False
    if not settings.live_model_enabled:
        raise RuntimeError('Live model required')
    worker = Trial(settings)
    worker.raw = worker.repo.repository
    worker.answers = NoReuse()
    worker.last_gc = time.monotonic()
    client = httpx.Client(base_url=settings.control_url+'/api/', timeout=30, trust_env=False)

    def call(method, path, **kwargs):
        response = client.request(method, path, **kwargs).raise_for_status()
        return response.json() if response.content else None

    def run(path, kind, body=None):
        start = time.monotonic()
        job = call('POST', path, json=body, headers={'Idempotency-Key': uid()})
        while job['state'] == 'QUEUED' and time.monotonic()-start < 25:
            time.sleep(.15)
            job = call('GET', 'jobs/'+job['id'])
        if job['state'] != 'READY':
            raise RuntimeError('Unexpected dispatch state', job['state'])
        claimed = worker.control.post('claim', {'worker':worker.identity, 'kinds':[kind]})
        if not claimed or claimed['id'] != job['id']:
            raise RuntimeError('Control plane not isolated; stopping')
        worker.execute(claimed)
        return call('GET', 'jobs/'+job['id']), round(time.monotonic()-start, 3)

    auth = call('POST','auth/register',json={'email':uid()+'@example.test','password':uid()})
    client.headers['Authorization'] = 'Bearer '+auth['token']
    course = call('POST','courses',json={'title':'配对评测'})['id']
    docs = json.loads(Path('eval/retrieval.json').read_text('utf-8'))['documents']
    data = ''.join(f"{i+1}\n00:{i:02}:00,000 --> 00:{i:02}:06,000\n{d['text']}\n\n"
                   for i,d in enumerate(docs)).encode()
    sha = hashlib.sha256(data).hexdigest()
    upload = call('POST','uploads',json=dict(courseId=course,name='lesson.srt',kind='SUBTITLE',
                  size=len(data),parts=1,sha256=sha))['id']
    call('PUT',f'uploads/{upload}/parts/0',content=data,
         headers={'X-Content-SHA256':sha,'Content-Type':'application/octet-stream'})
    asset = call('POST',f'uploads/{upload}/complete')['id']
    result,_ = run(f'assets/{asset}/process','INGEST')
    if result['state'] != 'SUCCEEDED':
        raise RuntimeError(result['state'], result.get('error'))
    report = Path('.local/verification') / ('paired-'+uid()+'.json')
    print(report,flush=True)
    rows = []
    for i,case in enumerate(json.loads(Path('eval/paired.json').read_text('utf-8'))):
        offset = i % len(ARMS)
        for arm in ARMS[offset:]+ARMS[:offset]:
            worker.arm = arm
            settings.semantic_review_enabled = arm == 'verify'
            chat = call('POST',f'courses/{course}/conversations',json={'title':arm,'assetId':asset})['id']
            job,seconds = run(f'conversations/{chat}/messages','ASK',{'question':case['question']})
            usage = call('GET',f"jobs/{job['id']}/usage")
            rows.append(dict(case=case['id'],question=case['question'],arm=arm,seconds=seconds,
                             model=settings.deepseek_model,profile=settings.llm_profile,mode='live',
                             corpus_sha256=sha,job=job['id'],usage=usage,state=job['state'],
                             error=job.get('error') or ('' if job['state']=='SUCCEEDED' else job['state']),
                             result=json.loads(job.get('result') or '{}')))
            atomic_json(report,rows)
            print(case['id'],arm,job['state'],seconds,len(usage),flush=True)
            if not usage or any(u['state'] != 'SETTLED' for u in usage):
                raise RuntimeError('Inspect usage before continuing')


if __name__ == '__main__':
    main()
