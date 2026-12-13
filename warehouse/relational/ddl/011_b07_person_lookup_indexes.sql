CREATE INDEX IF NOT EXISTS person_name_idx
    ON relational_full.person (name);

CREATE INDEX IF NOT EXISTS person_name_key_idx
    ON relational_full.person (name_key);

CREATE INDEX IF NOT EXISTS entity_person_person_role_idx
    ON relational_full.entity_person (person_id, role);

ANALYZE relational_full.person;
ANALYZE relational_full.entity_person;
