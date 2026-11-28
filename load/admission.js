import http from 'k6/http';
import {check} from 'k6';
import {Counter,Trend} from 'k6/metrics';

const owners=JSON.parse(open(__ENV.SEED));
const latency=new Trend('admission_latency_ms',true);
const mismatch=new Counter('idempotency_mismatch');
const seen={};
export const options={scenarios:{submit:{executor:'per-vu-iterations',vus:10,iterations:20,maxDuration:'90s'}},
  thresholds:{checks:['rate==1'],idempotency_mismatch:['count==0']}};

export default function(){
  const owner=owners[__VU-1],key='load-'+(__ITER%2);
  const response=http.post('http://127.0.0.1:8096/api/assets/'+owner.assets[__ITER%2]+'/process',null,
    {headers:{Authorization:'Bearer '+owner.token,'Idempotency-Key':key}});
  latency.add(response.timings.duration);
  let job={};try{job=response.json();}catch{}
  check(response,{'accepted or replayed':r=>r.status===200&&!!job.id});
  const prior=seen[key];if(prior&&prior!==job.id)mismatch.add(1);else mismatch.add(0);
  seen[key]=job.id;
}

export function handleSummary(data){
  return {[__ENV.RESULT]:JSON.stringify(data,null,2),stdout:JSON.stringify({checks:data.metrics.checks,latency:data.metrics.admission_latency_ms})+'\n'};
}
