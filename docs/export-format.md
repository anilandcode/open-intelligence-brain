# Open Brain export format

Open Brain exports a snapshot of one workspace through `GET /api/v1/export` or `POST /api/v1/export`. Without a passphrase, either returns the plaintext JSON payload below. With a passphrase, the response is an encrypted JSON envelope. The console and the `openbrain export` CLI save that envelope as a `.oib` file.

## JSON payload (schema v4)

The top-level object contains:

- `schema_version`: integer `4`.
- `exported_from`: string `"open-intelligence-brain"`.
- `workspace`: object containing `id` (the source workspace ID).
- The collections below, each an array of objects (possibly empty).

Fields in the table are strings unless annotated. A `?` denotes a field whose value can be JSON `null`; the current exporter still writes the key. Timestamps are ISO 8601 strings and may omit a UTC offset. IDs are opaque strings; a reference may be absent from the snapshot when its target is out of scope. String fields described as **JSON text** contain a serialized JSON array, not an embedded array.

| Collection | Row fields |
| --- | --- |
| `sources` | `id`, `workspace_id`, `title`, `kind`, `sensitivity`, `content`, `created_at` |
| `source_versions` | `id`, `source_id`, `version` (integer), `content_hash`, `content`, `parser_version`, `change_note`, `created_at` |
| `source_spans` | `id`, `source_version_id`, `start_offset` and `end_offset` (integer character offsets, start inclusive and end exclusive), `text`, `span_hash`, `speaker?` |
| `proposals` | `id`, `source_id`, `type`, `statement`, `rationale`, `source_excerpt`, `status`, `critic_notes`, `summary`, `tags` (JSON text), `conflict_with_id?`, `conflict_note?`, `relation`, `target_knowledge_id?`, `inferred` (boolean), `derived_from` (JSON text list), `confidence?` (number), `entities` (JSON text), `time_sensitive` (boolean), `created_at` |
| `proposal_evidence` | `proposal_id`, `source_version_id`, `source_span_id?` |
| `knowledge` | `id`, `proposal_id`, `source_id`, `type`, `statement`, `rationale`, `source_excerpt`, `status`, `version` (integer), `valid_from?`, `valid_to?`, `superseded_by?`, `inferred` (boolean), `summary`, `tags` (JSON text), `approved_at`, `as_of?`, `review_by?`, `expires_at?`, `last_reviewed_at?` |
| `knowledge_edges` | `id`, `workspace_id`, `from_knowledge_id`, `to_knowledge_id`, `relation`, `proposal_id?`, `created_at` |
| `knowledge_revisions` | `id`, `knowledge_id`, `revision` (integer), `statement`, `rationale`, `source_id`, `source_version_id`, `source_span_id?`, `source_excerpt`, `change_note`, `approved_at` |
| `entities` | `id`, `kind`, `name`, `key`, `aliases` (JSON text), `created_at` |
| `knowledge_entities` | `knowledge_id`, `entity_id` |
| `eval_questions` | `id`, `question`, `expected_ids` (JSON text), `expect_abstain` (boolean), `note`, `created_at` |
| `audit_events` | `id`, `action`, `resource_type`, `resource_id`, `detail`, `created_at` |

The source and span hashes are SHA-256 hex digests of the corresponding UTF-8 text. The export is scoped to what the caller can read; for example, a member's snapshot omits private sources and leaves `eval_questions` empty. This is not a database dump: it does not carry workspace credentials, ACLs, or embeddings.

### Schema compatibility

Current exports write schema v4. The server accepts v3 and v4 payloads for restore, subject to restore preview and workspace checks. Earlier backups can omit fields added since they were written (such as temporal knowledge fields) as well as the optional `entities`, `knowledge_entities`, `eval_questions`, and `knowledge_edges` collections. The other eight collections are required for server restore. Decrypting a file offline does not validate that it can be restored.

## Encrypted backup (`.oib`)

The downloaded file is UTF-8 JSON with four fields:

| Field | Value |
| --- | --- |
| `schema_version` | Integer `4` |
| `format` | String `"encrypted_v4"` |
| `workspace_id` | Source workspace ID (visible without decryption) |
| `encrypted_data` | Standard Base64 string encoding the full byte sequence below |

For passphrase exports, use `POST /api/v1/export` with a JSON body such as `{"passphrase":"..."}`. The body supports arbitrary Unicode passphrases. `GET /api/v1/export` also accepts the `X-Brain-Encryption-Passphrase` header for ASCII or Latin-1 passphrases. Requests that include a `passphrase` query parameter are rejected with HTTP 400, including when the value is empty. Never put a backup passphrase in a URL. The envelope metadata is not authenticated; use the workspace and schema version inside the decrypted payload.

Base64-decoding `encrypted_data` produces these bytes, with no separators or lengths beyond the header:

| Offset (zero-based) | Length | Contents |
| --- | --- | --- |
| 0 | 11 bytes | ASCII magic header `OIB_ENC_V1:` |
| 11 | 16 bytes | Random salt |
| 27 | Remaining bytes | URL-safe Base64 [Fernet token](https://github.com/fernet/spec/blob/master/Spec.md), including its padding |

To decrypt, derive 32 bytes from the UTF-8 passphrase (no trimming or normalization) and the stored salt using PBKDF2-HMAC-SHA256 with **100,000 iterations**. URL-safe Base64-encode those 32 bytes (with padding) to obtain the key passed to a Fernet library. Fernet splits the derived bytes into a 16-byte HMAC-SHA256 signing key and a 16-byte **AES-128-CBC** encryption key; the 32-byte derivation does not mean AES-256. The Fernet token carries a timestamp and IV. Verify the token's authentication and decrypt it without imposing a token age limit. The resulting bytes are the UTF-8 JSON payload above.

`OIB_ENC_V1:` versions the binary container, independently of the JSON payload schema and the envelope's `encrypted_v4` format marker. Do not try to decrypt unknown container versions using the v1 parameters.

## Read a backup offline

Copy [`scripts/oib_reader.py`](../scripts/oib_reader.py) to a machine with Python 3 and `cryptography` installed (install with `python3 -m pip install cryptography` if needed). The script does not need the Open Brain package, a server, a database or a network connection. It accepts the downloaded `.oib` envelope or the raw container bytes obtained by Base64-decoding `encrypted_data`.

```sh
python3 oib_reader.py inspect backup.oib
python3 oib_reader.py decrypt backup.oib > backup.json
```

`inspect` prints authenticated workspace metadata, schema version and row counts as JSON, without dumping records. `decrypt` writes the complete plaintext JSON to standard output. Protect the plaintext output and avoid overwriting the original encrypted file through shell redirection.

The reader prompts without echoing the passphrase by default; for automation, supply `OIB_PASSPHRASE` in the environment. An explicit `--passphrase` overrides the environment, but can expose the passphrase in shell history and process listings. A wrong passphrase and tampered ciphertext both fail authentication.
