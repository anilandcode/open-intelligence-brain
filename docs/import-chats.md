# Import ChatGPT and Claude conversations

Open Brain can read a ChatGPT or Claude export and stage selected conversations
as transcript sources. Export the data from the provider first:

- **ChatGPT:** Settings → Data controls → Export.
- **Claude:** Settings → Privacy → Export data.

In the live console, open **Import → ChatGPT / Claude** and choose the provider's
`.json` export or `.zip` archive. Review the conversation titles, dates, user
message counts, and sizes, then select what to import. Unreadable conversations
are counted and skipped with a warning. The console selects readable
conversations by default, imports only your words unless assistant replies are
explicitly enabled, and keeps visibility **Private** unless you choose
otherwise. Select no more than 500 conversations at a time. After import, use
**Review new proposals** to open the inbox.

The importer accepts the provider's raw JSON export or a ZIP containing
`conversations.json` (at any directory depth). Uploads are limited to 50 MB;
the uncompressed `conversations.json` member is limited to 50 MB and a 100:1
compression ratio. The API parses at most two exports at a time and answers
`429` when a slot does not free up within 30 seconds. A request can import at
most 500 conversations.

Start with a preview:

```bash
openbrain import-chats conversations.zip
```

The preview lists conversation IDs, dates, turn counts, and character counts;
it does not create sources. Import selected conversations by ID, or import all
conversations in the export:

```bash
openbrain import-chats conversations.zip --select CONVERSATION_ID
openbrain import-chats conversations.zip --all
```

Malformed conversations are listed separately as unreadable, with a short
reason and any available ID and title; message text is never included in that
diagnostic. The console warns that unreadable conversations will be skipped.
Imports skip unreadable conversations only when selected (or when using
`--all`). If the export contains no readable conversations, the request is
rejected.

By default, only your own (`user`/`human`) turns are imported. Assistant
responses are model-generated text, not necessarily your knowledge, so they
are excluded unless you explicitly opt in:

```bash
openbrain import-chats conversations.zip --select CONVERSATION_ID --include-assistant
```

Assistant turns retain a `ChatGPT` or `Claude` speaker label. Imported sources
are private by default; `--sensitivity` can set them to `internal` or `public`
when appropriate. Conversations with less than 20 characters of selected text
are skipped. Long conversations are split into transcript source parts at turn
boundaries. Re-importing a source part with the same content in the same
workspace skips it as already imported.

Imports create transcript sources and review proposals through the normal
capture path. Nothing is approved automatically, and no canonical knowledge is
created by the import itself. Review proposals in the console before relying on
them. The SDK also exposes `Brain.preview_chat_import(path)` and
`Brain.import_chats(path, ...)`; the API endpoints are
`POST /api/v1/import/chats/preview` and `POST /api/v1/import/chats`.

The importer does not log conversation content. Treat export files as sensitive
and keep them in a secure location.
