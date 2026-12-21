ALTER TABLE policy_clause_embeddings
    ADD COLUMN IF NOT EXISTS search_vector tsvector
    GENERATED ALWAYS AS (to_tsvector('english', coalesce(title, '') || ' ' || coalesce(clause_text, ''))) STORED;

CREATE INDEX IF NOT EXISTS ix_policy_clause_embeddings_search
    ON policy_clause_embeddings USING gin(search_vector);