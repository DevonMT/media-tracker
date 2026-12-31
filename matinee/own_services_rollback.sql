-- Undo own_services.sql: one list for everyone again, the owner's (#275).
--
-- Run this FIRST, then put the code from before #275 live straight after. In
-- between, Settings and Recommend fail, and nothing is shown. The other way
-- round, the old code reads the new shape as one list and shows everybody's
-- services, with what they pay, to anybody signed in.
--
-- Other people's services can't stay in the old shape. They are copied to
-- watch_platform_people (which the matinee role can't read) before they go.
-- own_services.sql does not put them back by itself.
-- Run as the platform's owner login, with matinee.owner set the same way.
-- Safe to run twice.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.watch_platform IN ACCESS EXCLUSIVE MODE;

DO $$
DECLARE
  who    text := NULLIF(current_setting('matinee.owner', true), '');
  owner  text;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.watch_platform'::regclass
                    AND attname = 'user_id' AND NOT attisdropped) THEN
    RAISE NOTICE 'Services are already one list. Nothing was changed.';
    RETURN;
  END IF;
  SELECT id INTO owner FROM public."user" WHERE lower(email) = lower(who);
  IF owner IS NULL THEN
    RAISE EXCEPTION 'Set matinee.owner to the address of the account that owns the list. Nothing was changed.';
  END IF;
  CREATE TABLE IF NOT EXISTS public.watch_platform_people (
    user_id text NOT NULL REFERENCES public."user"(id) ON DELETE CASCADE,
    name text NOT NULL, active boolean NOT NULL, monthly_cost numeric(8,2) NOT NULL,
    can_rent boolean NOT NULL, saved_at timestamptz NOT NULL DEFAULT now());
  INSERT INTO public.watch_platform_people (user_id, name, active, monthly_cost, can_rent)
    SELECT user_id, name, active, monthly_cost, can_rent
      FROM public.watch_platform WHERE user_id <> owner;
  DELETE FROM public.watch_platform WHERE user_id <> owner;
  ALTER TABLE public.watch_platform
    DROP COLUMN user_id,             -- takes the per-person unique rule with it
    ADD CONSTRAINT watch_platform_name_key UNIQUE (name);
END $$;
COMMIT;
