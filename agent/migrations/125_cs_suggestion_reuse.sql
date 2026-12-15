-- Old suggestions stay readable. Only verified advice has a versioned business fingerprint.
ALTER TABLE cs_suggestions ADD COLUMN reuse_json JSON NULL;
