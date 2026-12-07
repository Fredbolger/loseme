# Paperless

## Purpose
How a Paperless-ngx source decides which Paperless documents it indexes.

## Requirements

### PAPERLESS-001: Whitelist selection
A Paperless source indexes only documents that are explicitly selected by its
scope. A scope with no tags, no correspondents and no document types selected
indexes no documents.
**Rationale:** a Paperless instance can hold far more than the user wants
searchable; nothing is indexed by accident.

**Scenarios:**
- Given a Paperless source with no tags, correspondents or document types selected
  When the source is scanned
  Then no documents are discovered

### PAPERLESS-002: Selections combine with OR
A document belongs to a Paperless source when it has at least one selected
tag, or its correspondent is a selected correspondent, or its document type is
a selected document type. Each document is discovered at most once per scan,
however many selections it matches.

**Scenarios:**
- Given a Paperless source with tag "travel" and document type "invoice" selected
  And document A has tag "travel" and type "letter"
  And document B has no tags and type "invoice"
  And document C has tag "travel" and type "invoice"
  And document D has no tags and type "letter"
  When the source is scanned
  Then A, B and C are discovered, each exactly once, and D is not
- Given a Paperless source with tags "travel" and "tax" selected
  When the source is scanned
  Then documents with either tag are discovered

## History
- NO-TICKET.paperless-filter-or: Paperless filters combine with OR (PAPERLESS-001, PAPERLESS-002)
