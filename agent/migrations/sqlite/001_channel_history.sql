CREATE TABLE channel_incidents(
    id INTEGER PRIMARY KEY, observed_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived_utc TEXT, legacy INTEGER NOT NULL, marks INTEGER NOT NULL,
    interruptions INTEGER NOT NULL DEFAULT 0, source_born TEXT, source_owner INTEGER);

CREATE UNIQUE INDEX one_open_incident ON channel_incidents((1))
    WHERE archived_utc IS NULL;

CREATE TRIGGER channel_failure_mark AFTER UPDATE OF failed ON channel
WHEN NEW.failed=1 BEGIN
    UPDATE channel_incidents SET marks=marks+1 WHERE archived_utc IS NULL;
    INSERT INTO channel_incidents(legacy,marks,source_born,source_owner)
        SELECT 0,1,NEW.born,NEW.owner WHERE NOT EXISTS
        (SELECT 1 FROM channel_incidents WHERE archived_utc IS NULL);
END;

CREATE TRIGGER channel_failure_interrupted AFTER UPDATE OF busy,owner ON channel
WHEN NEW.failed=1 AND (NEW.busy<>0 OR NEW.owner IS NOT OLD.owner) BEGIN
    UPDATE channel_incidents SET interruptions=interruptions+1 WHERE archived_utc IS NULL;
END;
