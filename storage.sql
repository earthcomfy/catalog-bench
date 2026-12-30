-- Table bytes include FSM, VM and initialization forks. Break out TOAST heap
-- and all indexes exactly once, including the indexes on each TOAST relation.
WITH t AS (
    SELECT
        n.nspname AS design,
        c.relname AS relation,
        c.oid,
        c.reltoastrelid AS tid
    FROM pg_class AS c
    INNER JOIN pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = any(%s) AND c.relkind = 'r'
)

SELECT
    design,
    relation,
    pg_table_size(oid) - coalesce(pg_total_relation_size(nullif(tid, 0)), 0) AS "heap",
    coalesce(pg_table_size(nullif(tid, 0)), 0) AS "toast",
    pg_indexes_size(oid) + coalesce(pg_indexes_size(nullif(tid, 0)), 0) AS "indexes",
    pg_total_relation_size(oid) AS total
FROM t
ORDER BY 1, 2
