# Skill sources

| Skill | Source | Commit | Licence |
|---|---|---|---|
| `show-me-your-work`, `principle-test-behavior-not-implementation`, `benchmark-checklist`, `teach` and its helpers `how`, `why` and `unslop` | [Aqua-123/pstack-for-codex](https://github.com/Aqua-123/pstack-for-codex/tree/8d21ce03235e59f4cd3b7f3c5ea1bec11c16c96a), a Codex port of [pstack](https://github.com/cursor/plugins/tree/main/pstack) | `8d21ce0` | MIT, see [LICENSE](LICENSE) and [NOTICE](NOTICE) |
| `ponytail-review`, `ponytail-audit` | [DietrichGebert/ponytail](https://github.com/DietrichGebert/ponytail/tree/ebd8654c2c627f721eb8f9c0d1bd4090a29f9e10/skills), the review and audit skills only | `ebd8654` | MIT, see [ponytail-review/LICENSE](ponytail-review/LICENSE) |

The skill files are copied unchanged. Codex reads this folder directly; Claude Code reads it through the `.claude/skills` link at the repository root, so both agents use the same files. Only the two `agents/openai.yaml` files in the ponytail skills were added, so that Codex loads it only when named, like the others. The ponytail plugin and its hooks are not installed: they change the agent's behaviour on every task.

`how` and `why` point to pstack's `poteto-mode/references/codex-agent-runtime.md`, which is not copied. It is the same file as `show-me-your-work/references/codex-agent-runtime.md`, and both skills work without it.
