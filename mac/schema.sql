PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL,
 suffix TEXT NOT NULL, quality INTEGER NOT NULL, destination TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'Queued', bytes INTEGER NOT NULL DEFAULT 0,
 total INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '',
 output TEXT NOT NULL DEFAULT '', created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- Additive migration shared by the app, native bridge, and worker.
CREATE TABLE IF NOT EXISTS job_progress (
 job_id TEXT PRIMARY KEY, stage TEXT NOT NULL, track TEXT NOT NULL DEFAULT '',
 estimated INTEGER NOT NULL DEFAULT 0, fragment INTEGER NOT NULL DEFAULT 0,
 fragments INTEGER NOT NULL DEFAULT 0, speed REAL, eta REAL, sampled REAL
);
CREATE TRIGGER IF NOT EXISTS progress_claim AFTER UPDATE OF state ON jobs
WHEN NEW.state='Downloading' AND OLD.state<>NEW.state BEGIN
 INSERT OR REPLACE INTO job_progress(job_id,stage) VALUES(NEW.id,'Preparing');
 UPDATE jobs SET bytes=0,total=0 WHERE id=NEW.id AND kind<>'direct';
END;
CREATE TRIGGER IF NOT EXISTS progress_inactive AFTER UPDATE OF state ON jobs
WHEN NEW.state<>'Downloading' BEGIN
 UPDATE job_progress SET speed=NULL,eta=NULL,sampled=NULL WHERE job_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS progress_delete AFTER DELETE ON jobs BEGIN
 DELETE FROM job_progress WHERE job_id=OLD.id;
END;

CREATE TABLE IF NOT EXISTS stream_choices (
 job_id TEXT PRIMARY KEY, audio TEXT NOT NULL, subtitle TEXT NOT NULL, container TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS choices_delete AFTER DELETE ON jobs BEGIN
 DELETE FROM stream_choices WHERE job_id=OLD.id;
END;

CREATE TABLE IF NOT EXISTS direct_attempts (
 id INTEGER PRIMARY KEY,
 job_id TEXT NOT NULL,
 started REAL NOT NULL,
 request_range TEXT NOT NULL,
 hops TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS attempts_job ON direct_attempts(job_id,id);
CREATE TRIGGER IF NOT EXISTS attempts_delete AFTER DELETE ON jobs BEGIN
 DELETE FROM direct_attempts WHERE job_id=OLD.id;
END;

CREATE TABLE IF NOT EXISTS direct_referrers (
 job_id TEXT PRIMARY KEY,
 origin TEXT NOT NULL,
 endpoint TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS referrers_delete AFTER DELETE ON jobs BEGIN
 DELETE FROM direct_referrers WHERE job_id=OLD.id;
END;

CREATE TABLE IF NOT EXISTS direct_request_context (
 job_id TEXT PRIMARY KEY,
 referrers TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS request_context_delete AFTER DELETE ON jobs BEGIN
 DELETE FROM direct_request_context WHERE job_id=OLD.id;
END;
