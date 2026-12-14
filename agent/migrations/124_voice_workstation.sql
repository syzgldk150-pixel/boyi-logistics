-- One experimental workstation, independent of the production device and its authorizations.
CREATE TABLE IF NOT EXISTS voice_workstation (
 id INT PRIMARY KEY, issuer VARCHAR(128), pair_digest CHAR(64), expires DATETIME(6),
 device_digest CHAR(64), paired DATETIME(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO voice_workstation(id) VALUES(1);
