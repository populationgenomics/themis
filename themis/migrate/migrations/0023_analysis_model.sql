-- 0023_analysis_model.sql -- stores the model and the effort level an Analysis's session runs on
-- (agent-runtime.md, "The model and effort of an Analysis"). model_id is the provider's id of the
-- model and effort the provider's word for the level, one of its five levels today, both as the
-- provider's record of the session states them when the web tier creates it. The level is stored
-- as the provider states it, so its vocabulary is not closed here. Both are NULL in a row whose
-- writer recorded neither: a row older than the columns, a row the web tier writes before it
-- records the values, and the row of a run the platform does not hold. Nothing recorded what
-- those ran on, and no value is made up for them. The table's existing grants cover the new
-- columns.
ALTER TABLE analyses
    ADD COLUMN model_id text,
    ADD COLUMN effort text,
    ADD CONSTRAINT analyses_model_id_check CHECK (model_id ~ '\S'),
    ADD CONSTRAINT analyses_effort_check CHECK (effort ~ '\S'),
    ADD CONSTRAINT analyses_effort_with_model_check CHECK (effort IS NULL OR model_id IS NOT NULL);
