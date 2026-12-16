-- Privacy screen (vision/redact.py): a JSON record of the items blacked out of the stored
-- photo before anything else is made from it. NULL means the photo was never screened.
ALTER TABLE photos ADD COLUMN redaction TEXT;
