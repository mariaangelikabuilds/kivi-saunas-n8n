# 11 Ask the database

**Purpose.** Let someone in the business ask a question in plain English ("which products are
below their reorder point?") and get an answer from the database, without letting the AI
read customer details, change data or slow the database down.

**Trigger.** `POST /webhook/ops/ask` (header `X-Kivi-Ops-Key`), body `{"question": "..."}`.

**Steps.**
1. *Validate question*: 5 to 500 characters, or 400 with the problems listed.
2. *Describe the reporting views*: reads the column list and comments of the `analytics`
   views from `information_schema`, so the AI always sees the views as they are now.
3. *Ask the AI for SQL*: Claude Messages API with a JSON schema answer (`sql`, `explanation`,
   or `cannot_answer` with a reason). 429, 5xx and 529 are retried with backoff.
4. *Check the SQL* (Code node): one statement, starts with SELECT or WITH, no comments, no
   writing or admin words, only `analytics.*` views, only an allowed list of functions. A
   failed check refuses the question: the SQL never reaches the database and is not sent back
   to the AI to "fix".
5. *Run it read-only*: as the `kivi_reader` login, through `analytics.run_readonly()`, which
   refuses a connection that can write, runs EXPLAIN first and refuses a plan above
   `ASK_MAX_COST`, and returns at most `ASK_MAX_ROWS` rows. The login has a 4 s statement
   timeout.
6. *Try again with the error?*: a database error (a wrong column, bad syntax) goes back to the
   AI once with the error message. A second failure ends the question.
7. *Ask the AI to write the answer* from the rows, then *Check the answer's numbers*: every
   number in the written answer must be in the rows, the row count or the question (rounding
   allowed). The AI may describe the rows but not calculate new figures.
   If not, the answer is withheld and the rows are returned on their own.
8. *Record the question* in `ai_questions` (SQL of every attempt, outcome, tokens), *Alert the
   team* if the SQL was refused, *Answer*.

**Writes.** `ai_questions`, chat (refusals), `integration_log`. Reads only `analytics.*`.

**Settings.** `LLM_API_URL`, `LLM_MODEL`, `ANTHROPIC_API_KEY` (as for 08), `ASK_MAX_COST`
(default 100000), `ASK_MAX_ROWS` (default 200). Default: the local mock, which answers the 14
questions in `ai/questions.json`.

**Tested by.** "11 Ask the database": 24 checks, covering good answers checked against the raw
tables, a wrong column fixed on the second try, an answer with made-up numbers withheld, SQL
that deletes, reads `customers`, hides a second statement, hides one in a comment, calls
`pg_read_file`, would scan millions of rows (EXPLAIN cost) or runs too long (timeout), a
question the views can't answer, the AI overloaded, and the database layer on its own (the
reader login can't read `customers`, can't delete through a view, can't switch to read-write).
More in [docs/ask-the-database.md](../ask-the-database.md).

**Not tested yet.** The real Claude API writing the SQL; questions in languages other than
English.
