# Codebase QA

Ask questions about your code and get answers that quote it by file and line.

![A question about an invented harbour booking system, with the method that answers it marked in the code](docs/images/main.png)

## What it does

For developers who are new to a codebase, or who have to answer for code they did not write.

- Upload a zip of the source code. It is read and never run.
- Ask a question in plain words, or search for a name such as `charge_card`. You get up to eight pieces of code,
  each with its file and lines, and the reader opens at the right place.
- With "Answer with AI", you also get a short answer. Each claim links to the lines it quotes.
- Look up a function, method or class, and see what calls it and what it calls.
- Upload a new version. Files that did not change are not read again. Older answers stay, and are marked when a file
  they used has changed.
- Projects and questions are shared with everybody in your organization.

![A method with the functions it calls](docs/images/definitions.png)

## How it works

```
zip ─► choose source files ─► remove credentials ─► save        (while you wait)
         │
         └► cut into functions, methods, classes, headings ─► words and embeddings   (in the background)

question ─► names + words + meaning ─► the best 8 pieces ─► AI answer, if asked for ─► check every quote
```

1. Hidden files, dependencies, build folders, lock files, files with private names and most of what your top
   `.gitignore` names are skipped. The Upload tab shows how many.
2. Python is parsed. JavaScript, TypeScript, Go and Rust are cut at their definitions by pattern. Markdown is cut at its
   headings. Everything else is cut into windows of 60 lines.
3. Three searches run for each question: names that look like code, words (BM25), and meaning (embeddings). Their
   ranks are joined. Tests rank lower, unless the question is about tests.

## Where AI is used, and how it is checked

- **Search by meaning** uses a small embedding model (`BAAI/bge-small-en-v1.5`) that runs on your own server.
- **The answer** is written by Claude, only when you ask for it, from the pieces that were found.
- Code then looks for every quote in the piece it cites, and works out the line numbers itself. A quote that is not
  there is shown as rejected, and its claim as not verified. An answer without any verified claim is shown as not
  answering the question.
- This proves that the quoted lines exist. It does not prove that they support the claim. Read them.
- Without AI, search, the reader and the list of definitions work the same, and the page says why there is no answer.

## How good it is

The invented shop that comes with the product has 10 files and 42 pieces. There are 20 questions about it with a known
right place in the code. On 24 December 2026:

| Search | Right place first | Among the first three |
|---|---|---|
| Names and words only | 11 of 20 | 15 of 20 |
| All three searches, as in the product | 16 of 20 | 17 of 20 |

```sh
uv run pytest -q -s -k "labelled_answers or real_embeddings" tests/unit/test_codebase_qa.py tests/integration/test_codebase_qa.py
```

The questions were written together with the code, and the project is tiny. The numbers guard against getting worse.
They do not predict results on your code. The AI answers have been tested with prepared replies only: live model output
has not been tried.

## Try it with the API

```sh
curl https://app.example.com/api/v1/codebase-qa/projects -H "Authorization: Bearer $KEY" \
  -F file=@code.zip -F name="Berth booking"
```
```json
{"id": "01a2a69b-c790-…", "name": "Berth booking", "status": "indexing", "version": 1, "files": 8, "skipped": 2, "redacted": 1, …}
```

When the project's status is `ready`, ask. Add `"explain": true` for an AI answer.

```sh
curl https://app.example.com/api/v1/codebase-qa/projects/$PROJECT/questions -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"text": "What happens when a hold runs out?"}'
curl https://app.example.com/api/v1/codebase-qa/projects/$PROJECT/questions/$QUESTION -H "Authorization: Bearer $KEY"
```
```json
{"status": "ready", "result": {"hits": [
  {"path": "berths/booking.py", "kind": "method", "name": "Bookings.confirm", "start": 26, "end": 32,
   "doc": "Turn a paid hold into a booking. A hold that ran out cannot be confirmed.",
   "found_by": ["keyword", "semantic"], "stale": false, …}, …]}, …}
```

## Limits

- **Size:** a zip of up to 5 MB, 5,000 source files, 500 kB for each file and 20 MB unpacked. The free plan holds 500
  pieces and 1 MB of code in all projects together, the team plan 5,000 pieces and 10 MB, the business plan 20,000
  pieces and 40 MB. A project of 500 functions is already too large for the free plan.
- **Time:** search by name and words works after seconds. Search by meaning takes longer: 2,653 pieces
  needed about nine minutes on a laptop that was busy with other work. The page says how far it is.
- **File types:** `.py .js .jsx .mjs .ts .tsx .go .rs .java .kt .rb .php .cs .c .h .cpp .swift .sh .sql .md .rst .toml
  .yaml .yml .css .html`. Others, such as `.vue` and `.json`, are skipped. The definitions list covers Python,
  JavaScript, TypeScript, Go and Rust.
- **`.gitignore`:** only the top one is read. Exceptions with `!` are not understood, so files they bring back are skipped.
- **Folders** named `build`, `dist`, `env`, `target` or `vendor` are always skipped, also when they hold your own code.
- **Search always returns the closest pieces,** also when nothing fits. When no word of the question is in the
  code, the page says so. Questions in other languages than English find less.
- **Callers and callees** are matched by name. Two functions with the same name are mixed, and calls through variables
  or strings are missed.
- **Questions:** the newest 200 of each project are kept. The AI reads at most 160 lines of each piece.

## Data and privacy

- **Stored:** the text of the chosen source files, their pieces, words and embeddings, the questions and the answers,
  with the email address of the person who uploaded or asked. The zip itself is not kept.
- **Removed before saving:** passwords, keys and tokens that are recognized, in code and in questions. A secret in an
  unusual form stays, so check your code first.
- **Who sees it:** everybody in your organization, and programs with one of its API keys. Every member can delete projects.
- **Sent to Anthropic:** the question and the pieces that were found, only with "Answer with AI". Embeddings are
  computed on your server.
- **How long:** until somebody deletes the project. This removes its code, questions and answers at once; backups
  keep them for 14 days.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/codebase_qa/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
