CREATE TABLE asset_publication (
    asset_id VARCHAR(36) NOT NULL,
    revision INT NOT NULL,
    index_key VARCHAR(64) NOT NULL,
    PRIMARY KEY (asset_id, revision)
);

INSERT INTO asset_publication(asset_id, revision, index_key)
SELECT id, CASE WHEN state='READY' THEN revision ELSE revision-1 END, index_key
FROM asset
WHERE state='READY' OR (state='UPLOADED' AND revision>1);
