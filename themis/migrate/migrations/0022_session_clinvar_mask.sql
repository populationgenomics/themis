-- 0022_session_clinvar_mask.sql -- stores an Analysis's ClinVar mask with its session
-- (sandbox-rpc-exposure.md, "The ClinVar mask"). clinvar_mask holds, in every row, the serialized
-- ClinVarMask message of the auth contract (schema/proto/themis/rpc/auth.proto). The empty mask
-- is zero bytes, and a row written before the column existed gets it. The table's existing grants
-- cover the new column.
ALTER TABLE session_context
    ADD COLUMN clinvar_mask bytea;

UPDATE session_context SET clinvar_mask = '';

ALTER TABLE session_context
    ALTER COLUMN clinvar_mask SET NOT NULL;
