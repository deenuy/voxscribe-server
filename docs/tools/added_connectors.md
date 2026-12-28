# Added connectors

## What it does

Lets a person add any MCP server by its address, and use its tools: on the connector's page, or by
saying "ask Garden Notes about roses", with the name they gave it. Personal only.

## How it works

The person looks at a server before anything is stored: which tools it has, in the server's own words, and whether it says
that a tool only reads. They tick the ones the assistant may use. The engine keeps a digest of each tool's whole definition.

```
understand ──> do ──> check ──> write ──> say
```

- `understand` finds the connector by the name the person gave it, and a ticked tool that only reads and needs nothing but
  words. No model chooses a tool or its arguments. When none fits, it says to use the connector's page.
- `do` visits the server, compares the tool with the digest, and calls it. One that changed is not called until the
  person has looked again.
- `write` is the reply model, which is given the first 4,000 characters of what came back, as untrusted data.

A tool that changes something is run only by the person, on its page.

## Files

- `app/local/connectors/added.py`: the rules, the store and the call
- `app/local/tool_graphs/added.py`: the words and the steps
- `app/local/routers/added_connectors.py`: the routes
- `app/local/tools/builtin.py`: the record `added.call`, which every call goes through

## Inputs, outputs and limits

- In: the connector, the tool, and its arguments as JSON, at most 20,000 characters.
- Out: `text`, at most 20,000 characters.
- Time limit: 30 s for a call, 12 s for a look, 20 s for a spoken question.
- At most 30 connectors, and 100 tools of each.

## Permissions and what leaves the machine

It is a remote tool: refused unless the person's privacy setting is "connectors". An address is https on the public
internet, or http on the engine's own computer; one that leads into a private network is refused, and no redirect is
followed. What leaves: what the person asks, and the key they gave, to that server only. Nothing names the person or the
device. The audit row keeps the connector, the tool, and a digest of the arguments.

A server is somebody else's program. Its words about itself are shown as plain text and reach no model and no log, and that
a tool "only reads" is its own claim, which nobody has checked.

## Settings and secrets

None in the engine's settings. A key is stored encrypted, like those of the other connectors, and is never shown again.

## Run it alone

Look at a server (put a real address in), with an engine running and the token in `VOXSCRIBE_TOKEN`:

```bash
curl -s -X POST http://127.0.0.1:8000/v1/added-connectors/look -H "Authorization: Bearer $VOXSCRIBE_TOKEN" \
  -H 'Content-Type: application/json' -d '{"address": "https://mcp.example.com/mcp"}'
```

## Test it

```bash
uv run --extra dev pytest tests/connectors/test_added_connectors.py -q
```

## What goes wrong and how to tell

- `credential_refused`: it needs a key, or did not accept the one given. A server that only takes a sign-in in the browser
  cannot be added yet.
- `tool_changed`, `tool_missing`: the server changed a tool. Open its page, look again and save.
- `private_address`, `needs_https`: the address is not one the engine visits.
- `wrong_address`: the server is there, not at this path. Many end in `/mcp`.
- `privacy_offline`: the person's privacy setting.
- Programs that have to be installed ("npx ...", "uvx ...") are not run: only servers with an address are added.

## Change or remove it

To remove the feature, delete the record, the `added` line in `TOOLS`, the files above, their tests, this page, and the
table of migration 038 with its keys.
