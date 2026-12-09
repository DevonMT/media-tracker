# Matinee (movie-tracker)

The estate's film and show tracker, served by FastAPI (`matinee/`) behind the
devondoes gateway. Tests: `python -m pytest -q matinee`. Template check:
`python -m matinee.check_templates`. Deploy: `bash scripts/deploy.sh`.

## Gotchas

- 2026-12-08: other people are shown by name, then username, then "somebody", never their address (#1207, the estate rule from #763). The rule is `matinee/names.py` (`shown_name`; `own_name` only for showing you yourself). People queries in `store.py` select `u.name, u.username` and add `shown`; templates print `.shown`. `test_names.py` fails if any SQL in `matinee/*.py` outside `store._asker`, `store.person_by_email`, `store.user_id_by_email` and `migrate.owner_id` reads an address or a whole user row (`u.*`), if anything but `circle` calls `_asker`, or if a template mentions `email`, prints a person row whole, or `| tojson`s a variable. On the Recommend page the asker is "You"; the model still gets their shown name. `python scripts/preview_people.py` serves the real pages over its fake database at http://127.0.0.1:8720 (use the IP: `localhost` may hit another dev server on ::1).
