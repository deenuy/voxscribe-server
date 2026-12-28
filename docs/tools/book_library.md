# Book library

## What it does

Answers from the person's own books in a Bookhound library. It can only read. Personal only.

| Ask | What happens | Model calls |
|---|---|---|
| "Do I have a book on leadership?", "find a book about tides in my library" | one search; the books that are on it | none |
| "Which books do I have by Doug Turnbull?" | up to three searches; only books that name the author | none |
| "Who wrote the book ...?", "when was it published?", "how many pages does it have?" | one search | none |
| "What chapters does AI-Powered Search have?" | find the title, then its details | none |
| "Read page 28 of AI-Powered Search", "pages 28 to 30 of ..." | find the title, then the pages, three at most | none |
| "What is AI-Powered Search about?" | find the title, then its summary | none for a short summary or when there is none, else one |
| "What do my books say about learning to rank?" | passages | one |
| "What does AI-Powered Search say about reranking?" | find the title, then passages, and only those of that book | one |
| just after an answer: "who wrote it", "read that page", "show me more", "next page" | the same, for the book or the list just given | as above |

On the library's own page every question is about books (`about: "book_library"`): "who wrote hamlet", "find leadership" and a bare
title are understood there, and a library that does not answer is not replaced by the web. Everywhere else a title of three words
or more is known by its capitals. For a shorter one, or a title in small letters, say "the book":
"what is the book Dune about". "What is Dune about" and "who wrote Hamlet" are not taken for the library.

## How it works

Bookhound has a connector of its own: an MCP service that Bookhound runs, on the same machine as the engine. The
engine is only a client of it. It never starts, stops, configures or changes anything of Bookhound's, and it has no
access to the library's database.

Each call is one visit (`services.py`): read the credential from the person's encrypted settings, connect to the
loopback address, compare the tool list with the approved digests, make the call, leave. Nothing is held open. When
the connector is stopped, the tool says so and is used again when the connector answers, with no restart.

A search finds by meaning as well as by words. What the assistant may see is decided by Bookhound: a folder that its
owner has kept from AI does not appear at all.

`library.py` keeps only the fields named there: the title, the number and the page for a citation, `words_matched` and
`matched_by` for how it was found, and `text_truncated` when a text was cut. A search for passages that finds nothing
says that this does not show that no book covers the subject, and points to `books.find`: a book that Bookhound has not
read in full has no passages yet.

A question about books is a run (`app/local/agents/`), and `app/local/agents/library/` is its librarian. Rules read the
question, choose every call and write every answer that the data already holds. For passages and long summaries one
model call puts the texts into words, and then the engine holds each sentence to them (`sources.py`):

- the model gives the number of a passage and the engine says the book and the page, so an answer always has its source
- a sentence is left out when it points to a passage that did not come back, when it names a page, a figure or a book or
  quotes words that are not in the texts, or when it shares nothing with them
- when nothing is left, or there is no model, the closest passage is quoted with its book and page

A search nearly always returns something. A book counts as being on a subject when its title, topics or authors have the
words, or when the library says that its summary has them. Any other is called the closest, and never a yes.

Of several editions the exact title is taken, then a finished book before an early version, then the newest year. The
other edition is named where it matters. "It" and "the next ones" are kept in memory for five minutes and three turns.
Nothing a book says is read for what to do next, and after the library was read nothing goes to the web by itself.

## Files

- `app/local/connectors/services.py`: a visit, what is remembered after a failure, and where the credential is read
- `app/local/connectors/client.py`: `open_service()`, the HTTP side: loopback only, no redirect, a size limit
- `app/local/connectors/library.py`: what is kept of each answer
- `app/local/connectors/catalog.py`: the connector `books`: its tools, digests, error codes and lines
- `app/local/agents/library/`: the questions. `words.py` the grammar, `steps.py` the calls, `titles.py` which book,
  `lines.py` the answers with no model, `shown.py` the same as cards for a screen, `sources.py` what a model wrote, `recent.py` "it" and "the next ones"
- `app/local/connector_secrets.py`: the encrypted store of credentials
- `app/local/tools/builtin.py`: the records `books.find`, `books.details`, `books.passages` and `books.page`
- `tests/connectors/library_service.py`: a pretend connector with an invented library

## Inputs, outputs and limits

- `books.find`: `query`, at most 300 characters; optional `limit`, 1 to 10; optional `offset`, 0 to 40.
- `books.passages`: the same.
- `books.details`: `document_id`.
- `books.page`: `document_id`, `start_page`, `end_page`. Three pages at most.
- Out: `text`, the answer as JSON of at most 20,000 characters, and `result_count`. `next_offset` in the answer gives
  the next results.
- Time limit: 15 s. An answer over one mebibyte ends the visit.
- Bookhound has limits of its own for each project: calls in a minute, and characters of book text in a day.

## Permissions and what leaves the machine

Nothing leaves the machine. The words of a search go to the connector on the loopback address. What comes back is
private and untrusted: it goes to the role that asked, and never to a log or an audit row, which keep digests.

Access is granted and withdrawn in Bookhound, by its owner:

- To grant it, the owner makes a credential for this engine there, and enters it once on VoxScribe's Tools screen.
- To withdraw it, the owner removes that credential there. The next call is refused, and no other project is touched.
  Deleting it on the Tools screen only makes the engine forget it.
- To replace it, the owner makes a new one and enters it in place of the old. It is used from the next call.

Running the connector is Bookhound's part as well.

## Settings and secrets

- `VOXSCRIBE_BOOKHOUND_URL`: where the connector listens. Unset: `http://127.0.0.1:8600/mcp`. It has to be a plain
  `http` address on the loopback interface.
- The credential, stored under the connector's name, `books`. It is encrypted with a key in the machine's keychain. It
  is read from there and from nowhere else: not from the environment, and not from a file.

## Run it alone

Against the pretend connector, with an invented library. It uses the engine's real client:

```bash
uv run --extra dev python -m tests.connectors.library_service books.passages '{"query": "fog bell"}'
```

There is no command that asks a real library, because its credential is only in a person's encrypted settings. Ask
through the engine, and look at the tool's state in `GET /v1/tools`.

## Test it

```bash
uv run --extra dev pytest tests/connectors/test_library.py -q -k "not encrypted_store"
uv run --extra dev pytest tests/agents/test_library_words.py tests/agents/test_library_steps.py -q
```

The test that is left out goes through the whole engine and needs the test database:

```bash
make test-db
uv run --extra dev pytest tests/connectors/test_library.py -q -k "encrypted_store"
uv run --extra dev pytest tests/agents/test_library_runs.py tests/agents/test_answer_cards.py -q
```

## What goes wrong and how to tell

- `no_secret`: no credential has been entered. `key_lost`: it cannot be decrypted any more; enter it again.
- `credential_refused`: it is wrong, or it was withdrawn. It is not tried again until it is replaced or five minutes
  have passed.
- `not_running`: nothing listens at the address.
- `wrong_address`: the address is not on the loopback interface, or the connector does not answer to that name.
- `too_many_calls`: said in one sentence. The engine sends nothing for a minute.
- `allowance_used`: said in one sentence. The tools that read text stop for an hour and then try again. `books.find` still
  works, and for "what do my books say about ..." it names the books that may cover it.
- `not_found`: no such number, or the book is not open to the assistant. The two look the same on purpose.
- `not_read_yet`: the book is known, and its text has not been read in full.
- `too_many_pages`, `bad_range`: the pages asked for.
- `bad_answer`: the answer had another shape than the one in `library.py`.
- `tool_changed`: Bookhound changed a definition. Only that tool is held back. The owner looks at the change on the tool's
  page, under Setup, and approves that version. The engine keeps the words of approved versions, so that the next change can be
  shown beside them (`app/local/connectors/approval.py`).

## Change or remove it

When Bookhound changes a tool, compare its new definition with what `library.py` keeps and what the record accepts,
then put the new digest in `catalog.py`. `definition_digest()` makes it from the name, the description and the two
schemas. A new error gets a code in `errors` and, when a person should hear more than the usual line, a line in
`lines`. To remove the tool, delete the records, the `books` line in `TOOLS`, the connector, its line in
`connector_secrets_catalog.py`, `library.py`, the tests and this page. `services.py` stays for other services.
