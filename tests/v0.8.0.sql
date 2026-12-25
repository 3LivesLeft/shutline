BEGIN TRANSACTION;
CREATE TABLE cases (
            id INTEGER PRIMARY KEY,
            company TEXT NOT NULL,
            email TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Draft'
        , request_url TEXT, is_test INTEGER NOT NULL DEFAULT 0, broker_id TEXT);
INSERT INTO "cases" VALUES(1,'Cognism','privacy@cognism.com','Sent',NULL,0,'cognism-uk');
INSERT INTO "cases" VALUES(2,'Databroker','compliance@data-broker.co.uk','Delivery needs review',NULL,0,'databroker-uk');
INSERT INTO "cases" VALUES(3,'Experian Marketing Services','customerservices@uk.experian.com','Queued',NULL,0,'experian-marketing-uk');
INSERT INTO "cases" VALUES(4,'192.com','','Awaiting email confirmation','https://www.192.com/c01/new-request/',0,NULL);
INSERT INTO "cases" VALUES(5,'Old Example Ltd','privacy@old.example','Deleted',NULL,0,NULL);
INSERT INTO "cases" VALUES(6,'Draft Example Ltd','privacy@draft.example','Draft',NULL,0,NULL);
INSERT INTO "cases" VALUES(7,'Reply-matching test','second@example.org','Draft',NULL,1,NULL);
CREATE TABLE deliveries (case_id INTEGER PRIMARY KEY, state TEXT NOT NULL, message_id TEXT);
INSERT INTO "deliveries" VALUES(1,'accepted','<case-1@example.org>');
INSERT INTO "deliveries" VALUES(2,'review','<case-2@example.org>');
CREATE TABLE mail_settings (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL);
INSERT INTO "mail_settings" VALUES(1,'{"smtp_enabled": true, "smtp_host": "smtp.gmail.com", "smtp_port": 465, "smtp_security": "tls", "smtp_sender": "alex@example.org", "smtp_username": "alex@example.org", "smtp_password": "secret"}');
CREATE TABLE mailbox (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL);
INSERT INTO "mailbox" VALUES(1,'{"host": "imap.gmail.com", "port": 993, "username": "alex@example.org", "password": "secret", "folder": "INBOX"}');
CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), details TEXT NOT NULL);
INSERT INTO "profile" VALUES(1,'{"first_name": "Alex", "last_name": "Example", "email": "alex@example.org", "region": "GB"}');
CREATE TABLE replies (
            case_id INTEGER NOT NULL, message_key TEXT NOT NULL, subject TEXT NOT NULL, suggestion TEXT, triage_state TEXT,
            PRIMARY KEY (case_id, message_key)
        );
INSERT INTO "replies" VALUES(1,'<r1@broker.example>','Re: Personal data removal request','{"outcome": "deleted", "quote": "We have deleted your data.", "asks_details": false}','pending');
CREATE TABLE send_queue (
            case_id INTEGER PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL
        );
INSERT INTO "send_queue" VALUES(3,'alex@example.org','customerservices@uk.experian.com','Hello,

I object to Experian Marketing Services using my personal data for direct marketing and associated profiling. Please register my details on your marketing suppression file and confirm the outcome.

Name: Alex Example
Email: alex@example.org

Thank you.');
CREATE TABLE triage_settings (id INTEGER PRIMARY KEY CHECK (id = 1), enabled INTEGER NOT NULL);
INSERT INTO "triage_settings" VALUES(1,1);
COMMIT;
