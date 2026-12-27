-- title is unique on (tmdb_id, kind), not on tmdb_id alone (#1399).
--
-- TMDB numbers films and shows separately, so film 1234 and show 1234 are two
-- titles. With tmdb_id unique by itself, whichever was added first held the
-- number and the other landed on its row.
--
-- Run as the platform's owner login: the matinee role can't alter a table.
--     psql -X -v ON_ERROR_STOP=1 -f title_kind.sql
-- Run it BEFORE the code that needs it. The code from before works on either
-- shape. The new code on the old shape can't add the second kind of a number.
-- Safe to run twice. It rewrites no row and can't fail on what is stored:
-- numbers that are unique alone are unique with their kind too.
-- schema.sql makes a new database in this shape. title_kind_rollback.sql undoes it.
BEGIN;
SET LOCAL lock_timeout = '5s';   -- give up rather than queue every page behind this

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                  WHERE conrelid = 'public.title'::regclass AND conname = 'title_tmdb_id_kind_key') THEN
    ALTER TABLE public.title ADD CONSTRAINT title_tmdb_id_kind_key UNIQUE (tmdb_id, kind);
  END IF;
END $$;

ALTER TABLE public.title DROP CONSTRAINT IF EXISTS title_tmdb_id_key;

-- The old rule under any other name would still merge the two kinds.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_index i
              WHERE i.indrelid = 'public.title'::regclass AND i.indisunique AND i.indnkeyatts = 1
                AND i.indkey[0] = (SELECT attnum FROM pg_attribute
                                    WHERE attrelid = i.indrelid AND attname = 'tmdb_id')) THEN
    RAISE EXCEPTION 'title.tmdb_id is still unique on its own, under another name. Nothing was changed.';
  END IF;
END $$;
COMMIT;
