# AI Code Guard Review Rubric

Use this rubric after running `inspect_changes` (or `python -m ai_code_guard inspect`).

## Output Format (Required)

Structure every review with these exact three sections:

1. `## Correctness Issues`
   - Concrete bugs, boundary/null/error-handling gaps, broken assumptions, security/path bugs, or root causes of failing checks.
2. `## Unnecessary Complexity`
   - Duplicate helpers, redundant wrappers, over-engineering, or excessive nesting—each proven with **Before**, **After**, and **Edge-Case Check**.
3. `## Verified OK`
   - Changed files and logic confirmed to be correct, concise, and free of bloat.

---

## 1. Correctness Checklist

Verify each changed file against:
- **Boundary & empty inputs:** `None`, `""`, `[]`, `{}`, `0`, negative numbers, single-element collections, off-by-one slices.
- **Error & exception handling:** Specific exceptions caught (no silent bare `except:` swallowing real errors), clear error messages, non-zero failure propagation.
- **State & side-effect safety:** No unintended mutation of caller-owned arguments, shared globals, or files outside repo bounds; atomic or backed-up writes where failure mid-way could corrupt state.
- **Resource & encoding hygiene:** Explicit `encoding="utf-8"` on text I/O, closed file handles/processes, timeouts on external calls.
- **Test, lint, and typecheck evidence:** Read actual `checks` output from `inspect_changes`. Never claim tests pass unless freshly observed passing.

---

## 2. Unnecessary AI Complexity Signals & Smells

Deterministic thresholds surfaced by `ai_code_guard.checks`:
- `max_function_lines > 50` — long function that should likely be split or simplified
- `max_nesting >= 4` — deep `if`/`for`/`try` nesting that benefits from early returns
- `max_params > 5` — over-parameterized signature
- `duplicate_lines >= 4` — repeated block that should be a small helper or loop
- `helper_matches` non-empty — newly added function/method closely matches an existing repo helper

Common AI-bloat patterns to flag:
- **Reinvented helper:** Writing a new parser/formatter/validator when an equivalent function already exists in the repo.
- **Single-use wrapper:** Adding a class, factory, interface, or pass-through wrapper used in only one place.
- **Speculative configurability:** Adding unused flags, plugin hooks, or fallback modes not requested by the task.
- **Dead or redundant branches:** Catching and re-raising without context, duplicating validation already enforced by the caller/type, or leaving unused imports/variables.

---

## 3. Mandatory Proof Rule: Before / After / Edge-Case Check

Never emit vague advice like *"consider simplifying this"*. Every complexity finding MUST include:

- **Before:** Exact snippet of the current code.
- **After:** Concrete simpler replacement (or reuse of the existing repo helper).
- **Edge-Case Check:** Explicit line-by-line confirmation that validation, error handling, return types, and edge cases remain identical.

If simplifying would drop an important guard or break an edge case, keep the guard and do **not** propose an unsafe simplification.

---

## 4. Negative Control Discipline (Clean Code)

If a diff is already minimal, reuses existing helpers, passes checks, and handles edge cases cleanly:
- Report `None` under `## Correctness Issues` and `## Unnecessary Complexity`.
- Summarize what was verified under `## Verified OK`.
- Do not fabricate style nitpicks or unnecessary churn.
