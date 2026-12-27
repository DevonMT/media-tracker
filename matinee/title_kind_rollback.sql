-- Undo title_kind.sql: tmdb_id unique on its own again (#1399).
--
-- Backing out the CODE does not need this. The code from before #1399 runs on
-- the new shape, so deploy the old commit and leave the table alone. Once a film
-- and a show share a number, that code picks either row for it, so a rating can
-- land on the wrong one: the old bug, for those numbers only. This file is
-- for wanting the old rule itself back, and only once the old code is live.
--
-- It refuses, changing nothing, while a film and a show share a number: the old
-- rule can't hold both, and which one goes is a person's call.
-- Run as the platform's owner login. Safe to run twice.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.title IN ACCESS EXCLUSIVE MODE;   -- no pair can arrive after the check

DO $$
DECLARE pairs text;
BEGIN
  SELECT string_agg(tmdb_id::text, ', ' ORDER BY tmdb_id) INTO pairs
    FROM (SELECT tmdb_id FROM public.title WHERE tmdb_id IS NOT NULL
           GROUP BY tmdb_id HAVING count(*) > 1) p;
  IF pairs IS NOT NULL THEN
    RAISE EXCEPTION 'A film and a show share these TMDB numbers: %. Nothing was changed.', pairs;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                  WHERE conrelid = 'public.title'::regclass AND conname = 'title_tmdb_id_key') THEN
    ALTER TABLE public.title ADD CONSTRAINT title_tmdb_id_key UNIQUE (tmdb_id);
  END IF;
END $$;

ALTER TABLE public.title DROP CONSTRAINT IF EXISTS title_tmdb_id_kind_key;
COMMIT;
