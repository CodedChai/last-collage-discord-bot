# Acceptance tests (axx)

Black-box checks of what the bot does, written as Gherkin in `features/` and run
by [axx](https://axx.nimbusxr.us). The pytest suite in `tests/` checks the parts;
these check that the parts work together against real Postgres and Redis and a
mock Last.fm.

## What runs

`axx run` starts two services from `axx.yaml`, runs the scenarios in parallel,
then stops everything:

- **infra**: `compose.yaml`, which runs Postgres, Redis and WireMock. WireMock
  stands in for both the Last.fm API and its album-art CDN. Its stubs are in
  `wiremock/mappings/` and the cover images in `wiremock/__files/covers/`.
- **bot**: `src/acceptance_harness.py`, which serves `POST /collage` in place of
  the Discord form. It builds a stand-in interaction and calls the same
  `handle_collage_submission` that `CollageModal.on_submit` calls. The JSON it
  returns lists what the bot replied to the user (`replies`) and what it posted
  to the channel (`posts`).

Discord itself isn't covered: the gateway connection, slash-command sync and
embed rendering stay with pytest and manual testing.

## Running it

You need Docker, the Python env with `requirements.txt` active, and axx
(`go install github.com/nimbusxr/axx/cmd/axx@latest`).

```sh
axx fmt && axx validate && axx run --compact
```

Scenarios assume a fresh stack, and `axx run` gives you one. If you keep
services up with `axx up`, the cache scenario's download count carries over
between runs.

## Adding a scenario

- Give each scenario its own Last.fm username and Discord user id, since
  scenarios run in parallel.
- Add that user's Last.fm responses as mappings in `wiremock/mappings/`.
- `axx steps` lists every step available.
