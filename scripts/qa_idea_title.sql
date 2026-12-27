-- Preview only. Review id, prompt and title before authorizing a separate commit.
BEGIN;
SELECT id, title FROM site_trends WHERE enabled ORDER BY id;
WITH candidates AS (
    SELECT id FROM site_trends
    WHERE title = 'Replace the woman in the first reference…'
      AND prompt LIKE 'Replace the woman in the first reference%'
    FOR UPDATE
)
UPDATE site_trends SET title = 'Замена героини по образцу', updated_at = now()
WHERE id IN (SELECT id FROM candidates) AND (SELECT count(*) FROM candidates) = 1
RETURNING id, title, prompt;
ROLLBACK;
