-- Streaming services belong to a person, not to the household (#275).
--
-- watch_platform held one list for everyone. Each row now has an owner, and a
-- name is unique per person. Every row that is there becomes the owner's: he
-- is the only one who could set them.
--
-- Run as the platform's owner login: the matinee role can't alter a table.
-- Say whose the list is with a setting, so no address is written here:
--     psql -X -v ON_ERROR_STOP=1 -c "SET matinee.owner = '<address>'" -f own_services.sql
-- Run it BEFORE the code that needs it. The code from before still reads on the
-- new shape, but its Save button on Settings fails until the new code is live.
-- The new code on the old shape fails on every page that reads services.
-- Safe to run twice: once the rows have owners it changes nothing, so a second
-- run never hands one person's services to somebody else, and needs no setting.
-- The table keeps its name, so the matinee role's grants still cover it.
-- schema.sql makes a new database in this shape. own_services_rollback.sql undoes it.
BEGIN;
SET LOCAL lock_timeout = '5s';   -- give up rather than queue every page behind this
LOCK TABLE public.watch_platform IN ACCESS EXCLUSIVE MODE;

DO $$
DECLARE
  who    text := NULLIF(current_setting('matinee.owner', true), '');
  owner  text;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.watch_platform'::regclass
                AND attname = 'user_id' AND NOT attisdropped) THEN
    RAISE NOTICE 'Services already belong to people. Nothing was changed.';
    RETURN;
  END IF;
  SELECT id INTO owner FROM public."user" WHERE lower(email) = lower(who);
  IF owner IS NULL THEN
    RAISE EXCEPTION 'Set matinee.owner to the address of the account that owns the list. Nothing was changed.';
  END IF;
  ALTER TABLE public.watch_platform
    ADD COLUMN user_id text REFERENCES public."user"(id) ON DELETE CASCADE;
  UPDATE public.watch_platform SET user_id = owner;
  ALTER TABLE public.watch_platform
    ALTER COLUMN user_id SET NOT NULL,
    DROP CONSTRAINT watch_platform_name_key,
    ADD CONSTRAINT watch_platform_user_id_name_key UNIQUE (user_id, name);
END $$;
COMMIT;
