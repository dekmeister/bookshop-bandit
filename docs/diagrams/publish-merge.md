# Publish and merge (activity)

A SysML activity diagram drawn as a Mermaid flowchart. Each instance publishes a
complete, allow-listed snapshot to its own path, and the viewer merges them. Instances
never talk to each other. Prose: [publishing.md](../publishing.md),
[spec.md › Visibility and publishing](../spec.md#visibility-and-publishing),
[spec.md › Multiple instances and merging](../spec.md#multiple-instances-and-merging).
Code: `publish/` and `merge.py`.

```mermaid
flowchart TD
  subgraph inst["Each instance: publish()"]
    direction TB
    db[("catalogue.sqlite")] --> build
    policy[/"policy.toml<br/>table defaults · columns · tag-group allow-list"/] --> build
    build["Build PublicSnapshot<br/>row visibility, NULL → table default · parent wins<br/>allow-listed columns + id · public, listed tag groups<br/>match keys from public data only"]
    build --> valid{"Valid against<br/>public.schema.json?"}
    valid -->|no| fail((("fail closed:<br/>nothing written")))
    valid -->|yes| outs["For each publish.outputs entry"]
    outs --> render["Publisher.render<br/>json → catalogue.json + manifest.json"]
    render --> preview[("data/publish/preview/&lt;name&gt;/<br/>diff against the last push")]
    preview --> push{"bookshop-bandit publish,<br/>or publish.auto = true?"}
    push -->|"no: run builds a preview only"| stop((("preview")))
    push -->|yes| target["Target.push: local · rsync<br/>temporary names, then rename, manifest last"]
    target --> logp["log publish.push"]
  end

  logp --> dest[("/instances/&lt;slug&gt;/")]
  dest --> list
  other[("Other instances'<br/>/instances/&lt;slug&gt;/")] --> list

  subgraph viewer["Viewer: merge() (reference in merge.py)"]
    direction TB
    list[/"instances.json<br/>one line per source"/] --> each["For each artefact"]
    each --> major{"Schema major<br/>supported?"}
    major -->|no| skipped["skipped whole"]
    major -->|yes| uniq{"Instance id not<br/>seen already?"}
    uniq -->|no| rejected["rejected: copied database?<br/>use instance fork"]
    uniq -->|yes| stale{"Built in the<br/>last 30 days?"}
    stale -->|no| warn["listed as stale, still merged"]
    stale -->|yes| accepted["accepted"]
    warn --> accepted
    accepted --> keys["Join works, strongest key first<br/>1 ol_work_key<br/>2 shared ISBN-13: ISBN wins over ol_work_key, logged<br/>3 manual match_key<br/>4 title + first author, fuzzy: same normaliser major,<br/>never within one instance or across different ol_work_keys"]
    keys --> fields["Merge each group<br/>newest built_at wins each field · conflicts reported<br/>editions by ISBN, holdings per source<br/>authors by ol_author_key or wikidata_qid, then name<br/>publishers by wikidata_qid, then name, imprints → parent"]
    fields --> result[/"merged works + sources + report<br/>(rejected, skipped, stale, conflicts)"/]
  end

  style fail stroke:#c0392b
```

**What this keeps:**
- Privacy is enforced once, at the snapshot. A publisher only renders it, so none can
  leak a private field, and the leak test runs every registered publisher against
  sentinel data (SC-17).
- A column, table or tag group that is not listed in the policy is never published.
- A snapshot is complete, not a delta. So the merge is stateless and idempotent, and a
  deleted book shows up as an absence.
- Privacy does not propagate between instances. A book that is private in one instance
  still shows if another instance publishes it.
