# Project instructions

## Project

This repository is a Python document search project. It uses Python 3.13, `uv`, Pydantic, FastAPI, SQLAlchemy, Alembic, OpenAI, and Qdrant.

Main code lives in `app/`. Unit tests live in `tests/unit/`. Database migrations live in `migrations/`. Project progress lives in `implementations/`.

The current code can read and index local PDFs and search their text through separate services. PostgreSQL models and a document lifecycle service exist, but the API does not call them yet. The API entry points are placeholders. Do not describe planned work as finished. Check the live files and tests before updating progress.

## Required work steps

For every task that adds or changes code:

1. Write a short plan before editing.
2. List the files, callers, settings, and tests the change may affect.
3. Write the test cases for the task before writing or changing the implementation.
4. Run the tests. Then write the implementation.
5. Run the tests again. Fix the implementation and repeat until every task test passes.
6. Do not change, weaken, skip, or remove a test just to make the code pass. If a test conflicts with the stated need, explain the conflict before changing the test.
7. A task is done only when all its test cases pass.

Keep changes small. Follow the code and error-handling patterns already in the project. Do not claim a test passed unless you ran it and saw it pass.

## Project progress

- Read `Master-Project-Plan.md` for the current roadmap and `PROJECT_HANDOFF.md` for historical handoff details.
- Read `implementations/README.md` for the progress-file rules.
- Keep `implementations/completed-work.md` limited to work found in this checkout. Separate code present from tests run.
- Keep one `implementations/phase-NN-*.md` file for each phase as it begins. Update the current phase file as work moves forward.
- Record the plan, test cases, implementation status, test results, and remaining work in that phase file.
