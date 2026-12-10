-- 0021_session_scope.sql -- stores an Analysis's data scope with its session
-- (access-control.md, "The data scope of an Analysis"). scope_family_ids holds the scope's list
-- in every row: a one-dimensional array of family ids, none of them NULL, or the empty array for
-- a session whose agent reads nothing from the sample registry. A row written before the column
-- existed gets the empty list. The table's existing grants cover the new column.
ALTER TABLE session_context
    ADD COLUMN scope_family_ids text[];

UPDATE session_context SET scope_family_ids = '{}';

ALTER TABLE session_context
    ALTER COLUMN scope_family_ids SET NOT NULL,
    ADD CONSTRAINT session_context_scope_family_ids_check CHECK (
        CASE
            -- array_ndims is NULL for an empty array, and array_position raises on a
            -- multidimensional one, so the CASE keeps it from running there
            WHEN cardinality(scope_family_ids) = 0 THEN true
            WHEN array_ndims(scope_family_ids) = 1
                THEN array_position(scope_family_ids, NULL) IS NULL
            ELSE false
        END
    );
