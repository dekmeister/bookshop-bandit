# Diagrams

Model views of bookshop-bandit, drawn in Mermaid in the style of SysML. The prose in
[spec.md](../spec.md) is the reference. A diagram shows how the parts fit, and the
spec states the rules. When the two disagree, the spec wins and the diagram is fixed.

| Diagram | SysML view | Mermaid type | Shows |
| --- | --- | --- | --- |
| [Structure](structure.md) | Block definition | `classDiagram` | Packages, the instance and its parts, the plugin ports and what implements them |
| [Interfaces](interfaces.md) | Internal block | `flowchart` | One instance's parts, the flows between them, and the untrusted-input boundary |
| [Ingestion](ingestion.md) | Activity | `flowchart` | `ingest()`, the auto-accept rule, review groups and resolution |
| [Shelf photo](shelf-photo.md) | Sequence | `sequenceDiagram` | The `shelf-photo` skill, for both the classical and the tiles pipeline |
| [Publish and merge](publish-merge.md) | Activity | `flowchart` | Policy → snapshot → publishers → targets, then the viewer's merge |

**Conventions:**
- `<<interface>>` marks a plugin port and `<<planned>>` marks something not built yet.
  In flowcharts, dashed outlines and links are planned.
- Names are the code's names (`ingest()`, `llm_tasks`, `Target.push`), so that a
  diagram can be checked against the source.
- Thresholds are shown with their defaults. The configured values come from
  `config.toml` and `profile.toml`.
