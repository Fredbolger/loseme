---
title: ML labels / tagging system plan
status: implemented
ticket: NO-TICKET
created: 2026-12-05
archived: 2026-12-06
---

# ML Labels / Tagging System — Implementation Plan

## 0. Design decision (read this first)

Don't build separate tables for "tags", "correspondents", "categories", etc.
Build **one generic labeling engine**: label *definitions* (the schema), label
*options* (allowed values, for select-type labels), and label *assignments*
(document ↔ value). New label dimensions ("urgency", "sentiment", "is_spam",
"custom_correspondent_bucket", …) are then just **rows**, not new tables,
routes, or migrations. This is the same reasoning that led you to store
Paperless credentials in a dedicated table rather than duplicating them in
`scope_json` — one clean extension point instead of N special cases.

This is intentionally kept **fully separate from Paperless tags**:
Paperless tags live in Paperless itself and are proxied read/write via
`server/paperless_api_client.py`. ML labels are 100% local to LoSeMe, apply
to *any* source type (filesystem, thunderbird, paperless alike), and are
meant to become ML training targets — so they must never be conflated with
Paperless's own tag system in the UI or the data model.

Labels attach to `document_part_id` (the same granularity Paperless tags
already use, and the same unit chunks/embeddings are keyed on) — no new
identity concept needed.

---

## 1. Database schema

New migration file (server-side SQLite metadata DB, same mechanism as
`server/storage/metadata_db/migrations/012_create_paperless_connections_table.py`):

**`server/storage/metadata_db/migrations/013_create_ml_labels_tables.py`**

```python
"""
Migration 013: Generic ML label engine.

Three tables:
  ml_label_definitions — the *schema* of a label dimension (one row per
                          dimension, e.g. "sentiment", "urgency", "topic")
  ml_label_options     — allowed values for select/multiselect definitions
  ml_document_labels   — the actual assignment: document_part_id -> value

To add a brand-new label dimension, insert a row into
ml_label_definitions (+ ml_label_options if it's a select type) via the
API/UI. No schema change, no migration, no route change required.
"""

def run(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ml_label_definitions (
            id           TEXT PRIMARY KEY,
            key          TEXT NOT NULL UNIQUE,   -- machine slug, e.g. "sentiment"
            name         TEXT NOT NULL,          -- display name, e.g. "Sentiment"
            description  TEXT,
            value_type   TEXT NOT NULL CHECK(value_type IN
                             ('select','multiselect','text','boolean','number')),
            color        TEXT,                   -- default swatch for this dimension
            is_active    INTEGER NOT NULL DEFAULT 1,
            created_at   TEXT NOT NULL,
            updated_at   TEXT NOT NULL
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ml_label_options (
            id             TEXT PRIMARY KEY,
            definition_id  TEXT NOT NULL REFERENCES ml_label_definitions(id) ON DELETE CASCADE,
            value          TEXT NOT NULL,         -- machine value, e.g. "positive"
            display_name   TEXT NOT NULL,         -- "Positive"
            color          TEXT,
            sort_order     INTEGER NOT NULL DEFAULT 0,
            UNIQUE(definition_id, value)
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ml_document_labels (
            id                TEXT PRIMARY KEY,
            document_part_id  TEXT NOT NULL REFERENCES document_parts(document_part_id) ON DELETE CASCADE,
            definition_id     TEXT NOT NULL REFERENCES ml_label_definitions(id) ON DELETE CASCADE,
            option_id         TEXT REFERENCES ml_label_options(id) ON DELETE CASCADE,
            text_value        TEXT,     -- used when value_type = 'text'
            number_value      REAL,     -- used when value_type = 'number'
            bool_value        INTEGER,  -- used when value_type = 'boolean'
            confidence        REAL,     -- NULL = human label; 0..1 = model prediction
            label_source      TEXT NOT NULL DEFAULT 'human' CHECK(label_source IN ('human','model')),
            created_at        TEXT NOT NULL,
            updated_at        TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ml_document_labels_doc ON ml_document_labels(document_part_id);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ml_document_labels_def ON ml_document_labels(definition_id);")
    conn.commit()
```

**Cardinality rule (enforced in the storage layer, not SQL):**
For `select` / `text` / `number` / `boolean` definitions, a document may have
**at most one** row per `definition_id` (upsert: delete-then-insert on
assign). For `multiselect`, multiple rows per `definition_id` are allowed
(one per selected option).

No change to `server/storage/metadata_db/db.py`'s `init_db()` — the
migration runner (`run_migrations`) already picks up new files automatically.

---

## 2. Backend storage module

**`server/storage/metadata_db/ml_labels.py`** (mirror `paperless_connections.py`'s
shape: dataclass-ish wrapper + plain functions using `execute`/`fetch_one`/`fetch_all`
from `storage.metadata_db.db`).

Functions to implement:

```
# Definitions
create_label_definition(key, name, value_type, description=None, color=None) -> dict
list_label_definitions(active_only=True) -> list[dict]
get_label_definition(definition_id) -> dict | None
update_label_definition(definition_id, **fields) -> dict | None
delete_label_definition(definition_id) -> bool   # cascades options + assignments

# Options (only relevant for select/multiselect)
create_label_option(definition_id, value, display_name, color=None, sort_order=0) -> dict
list_label_options(definition_id) -> list[dict]
delete_label_option(option_id) -> bool

# Assignments
assign_label(document_part_id, definition_id, *, option_id=None, text_value=None,
             number_value=None, bool_value=None, confidence=None, label_source="human") -> dict
    # for single-valued types: delete existing (document_part_id, definition_id) row(s) first
    # for multiselect: only delete the specific (document_part_id, definition_id, option_id) if re-assigning

remove_label_assignment(assignment_id) -> bool
get_labels_for_document(document_part_id) -> list[dict]   # joined with definition + option for display
list_documents_by_label(definition_id, option_id=None) -> list[str]  # document_part_ids, for future filtering/training export
```

Doc-comment at the top of the file should state the extension contract explicitly, e.g.:

```
# EXTENDING THIS SYSTEM
# ----------------------
# To add a new label dimension (e.g. "urgency"):
#   1. POST /ml-labels/definitions {"key": "urgency", "name": "Urgency",
#      "value_type": "select"}
#   2. POST /ml-labels/definitions/{id}/options for each allowed value
#   3. Done — it now shows up in the Labels tab and the document assigner
#      automatically. No code changes needed.
```

---

## 3. Backend API routes

**`server/api/app/routes/ml_labels.py`** — same shape as `paperless.py`
(Pydantic request/response models + thin route handlers calling the storage module).

```
POST   /ml-labels/definitions                        create_label_definition
GET    /ml-labels/definitions                         list (?active_only=true)
GET    /ml-labels/definitions/{definition_id}
PUT    /ml-labels/definitions/{definition_id}
DELETE /ml-labels/definitions/{definition_id}

POST   /ml-labels/definitions/{definition_id}/options  create option
GET    /ml-labels/definitions/{definition_id}/options
DELETE /ml-labels/options/{option_id}

GET    /ml-labels/documents/{document_part_id}         get_labels_for_document
POST   /ml-labels/documents/{document_part_id}          assign_label
DELETE /ml-labels/documents/{document_part_id}/{assignment_id}

# Phase 2 (see §8)
GET    /ml-labels/export?definition_id=...&format=jsonl   training-data export
```

Register in:
- `server/api/app/routes/__init__.py`: add `from .ml_labels import router as ml_labels_router`, add to `__all__`.
- `server/api/app/main.py`: `app.include_router(ml_labels_router)`.
- `server/api/app/core/auth.py`: no change needed — non-exempt paths are auth-gated by default, consistent with all other data routes.

---

## 4. Frontend types

**`client/npm/web-next/lib/types.ts`** — append:

```ts
export type LabelValueType = 'select' | 'multiselect' | 'text' | 'boolean' | 'number';

export interface MlLabelDefinition {
  id: string;
  key: string;
  name: string;
  description?: string | null;
  value_type: LabelValueType;
  color?: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface MlLabelOption {
  id: string;
  definition_id: string;
  value: string;
  display_name: string;
  color?: string | null;
  sort_order: number;
}

export interface MlDocumentLabel {
  id: string;
  document_part_id: string;
  definition_id: string;
  option_id?: string | null;
  text_value?: string | null;
  number_value?: number | null;
  bool_value?: boolean | null;
  confidence?: number | null;
  label_source: 'human' | 'model';
  // joined for display convenience (populate server-side in get_labels_for_document)
  definition_key?: string;
  definition_name?: string;
  option_display_name?: string | null;
}
```

---

## 5. Frontend hooks

**`client/npm/web-next/hooks/useMlLabels.ts`** — same pattern as
`usePaperlessTags.ts`: call the FastAPI backend **directly** via `api` from
`lib/api-client.ts` (no Next.js proxy route — this data has no device-local
file dependency, exactly like the existing comment in `usePaperlessTags.ts`
explains for Paperless).

```
useLabelDefinitions()                          // GET /ml-labels/definitions
useCreateLabelDefinition()                      // POST .../definitions
useUpdateLabelDefinition()                       // PUT .../definitions/{id}
useDeleteLabelDefinition()                       // DELETE .../definitions/{id}

useLabelOptions(definitionId)                    // GET .../definitions/{id}/options
useCreateLabelOption()                           // POST .../definitions/{id}/options
useDeleteLabelOption()                           // DELETE .../options/{id}

useDocumentLabels(documentPartId)                // GET /ml-labels/documents/{id}
useAssignLabel()                                 // POST /ml-labels/documents/{id}  (optimistic update, mirror useAddTag pattern)
useRemoveLabelAssignment()                       // DELETE /ml-labels/documents/{id}/{assignmentId}
```

Use the same `onMutate` optimistic-update / rollback pattern already used in
`useAddTag` / `useRemoveTag` in `usePaperlessTags.ts`.

---

## 6. Frontend: Labels management tab

New top-level page, added to the header nav next to Dashboard/Search/Runs/Storage/Sources.

**`client/npm/web-next/components/shell/Header.tsx`**: add
`{ href: '/labels', label: 'Labels' }` to `TABS`.

**`client/npm/web-next/app/labels/page.tsx`**: list of `MlLabelDefinition`
cards (reuse `Card`, `Badge`, `Button` from `components/ui/`). Each card:
name, key, value_type badge, color swatch, option chips (for select/multiselect),
edit/delete actions. A "+ New label" button opens a small form (name, key,
value_type select, color, and — if select/multiselect — an inline option
editor list). This is structurally the same as `SourceScopeEditor.tsx`'s
filter-editing UI, just managing definitions instead of assigning them.

**`client/npm/web-next/components/labels/LabelDefinitionForm.tsx`**: create/edit form.
**`client/npm/web-next/components/labels/LabelDefinitionCard.tsx`**: display + option management.

---

## 7. Frontend: assigning labels to a document

This is where it must be **visually and structurally separate** from Paperless tags.

**`client/npm/web-next/components/shared/DetailPanel.tsx`**: currently renders
a `TagEditor` inline in the meta bar, gated on `source_type === 'paperless'`.
Add a new, independent section **below** the meta bar (own bordered block,
own heading, own icon — do not reuse `TagEditor` or its styling):

```tsx
{/* ML Labels — local to LoSeMe, independent of Paperless tags, available for every source type */}
<div className="border-b border-border px-5 py-3">
  <div className="mb-2 flex items-center gap-1.5 text-[12px] font-semibold text-text-secondary">
    🏷️ ML Labels
  </div>
  <DocumentLabelAssigner documentPartId={activeDoc.document_part_id} />
</div>
```

Place this unconditionally (works for filesystem/thunderbird/paperless alike),
whereas the existing Paperless `TagEditor` stays exactly where it is, gated
on `source_type === 'paperless'`. Different heading, different icon, own
component — a reader should never confuse the two.

**`client/npm/web-next/components/labels/DocumentLabelAssigner.tsx`**:
- `useLabelDefinitions()` to enumerate all active dimensions.
- For each definition, render its current value (chip(s) from
  `useDocumentLabels(documentPartId)`) + an "add/change" control appropriate
  to `value_type` (select dropdown, multiselect chip-picker, boolean toggle,
  text input, number input).
- Calls `useAssignLabel()` / `useRemoveLabelAssignment()`.
- If there are zero label definitions yet, show an empty state linking to
  `/labels` ("No label dimensions defined yet — create one").

---

## 8. Frontend: Sources view integration (optional, light-touch)

In `client/npm/web-next/app/sources/page.tsx`'s `DocumentListItem`, add a
small badge showing label count (e.g. `🏷️ 2`) next to the existing chunk
badge, using a lightweight `useDocumentLabels` call (or a batched
`/ml-labels/documents/batch_get` endpoint if list performance becomes a
concern with many documents — not needed for MVP). Clicking the document
already opens `DetailPanel`, where the full assigner lives — no separate
assignment UI needed on the sources list itself.

---

## 9. Phase 2 (after the above is working)

- **`GET /ml-labels/export?definition_id=...&format=jsonl`**: joins
  `ml_document_labels` → `document_parts` and streams
  `{document_part_id, source_path, source_type, label, confidence}` rows for
  training. Caveat: raw document text is **not** persisted in
  `document_parts` today (only in `qdrant-hybrid`'s chunk payloads, via
  `text` field in `qdrant_store_hybrid.py`); if you're on plain
  `QdrantVectorStore`, the export can return chunk texts only if you
  switch to `qdrant-hybrid`, or you re-extract text from the source device
  at export time. Decide this before building the export endpoint.
- Bulk-assign from the Sources list (multi-select documents → apply label).
- `label_source='model'` + `confidence` columns already support a future
  workflow where a trained model pre-fills labels for human review/correction
  — no schema change needed when you get there.

---

## 10. File checklist

**Server**
- [ ] `server/storage/metadata_db/migrations/013_create_ml_labels_tables.py`
- [ ] `server/storage/metadata_db/ml_labels.py`
- [ ] `server/api/app/routes/ml_labels.py`
- [ ] `server/api/app/routes/__init__.py` (register router)
- [ ] `server/api/app/main.py` (include router)

**Client**
- [ ] `client/npm/web-next/lib/types.ts` (append types)
- [ ] `client/npm/web-next/hooks/useMlLabels.ts`
- [ ] `client/npm/web-next/app/labels/page.tsx`
- [ ] `client/npm/web-next/components/labels/LabelDefinitionForm.tsx`
- [ ] `client/npm/web-next/components/labels/LabelDefinitionCard.tsx`
- [ ] `client/npm/web-next/components/labels/DocumentLabelAssigner.tsx`
- [ ] `client/npm/web-next/components/shell/Header.tsx` (add nav tab)
- [ ] `client/npm/web-next/components/shared/DetailPanel.tsx` (add ML Labels section)
- [ ] `client/npm/web-next/app/sources/page.tsx` (optional badge)
