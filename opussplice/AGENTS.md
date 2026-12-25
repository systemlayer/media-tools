# Repository Guidelines

## Hard restrictions

- Use Git only for read-only inspection. Never run any Git operation that writes or changes repository state, including staging, committing, amending, rebasing, merging, resetting, restoring, checking out, switching, creating or deleting branches or tags, modifying remotes or configuration, or pushing.
- Never download binaries, packages, extensions, scripts, dependencies, or type definitions from the internet. This applies to every ecosystem, including indirect downloads by package managers, installers, and other tools.
- Never download source code from the internet to build a binary or runtime, including Node.js or Python.
- Read-only consultation of online source code and documentation is allowed, including source code and documentation for packages, extensions, and scripts.
- Install or retain locally available packages, dependencies, or type definitions only when the user explicitly requests it. A request to implement, run, or test something does not implicitly authorize dependency downloads. Explicit permission does not override the download prohibitions above.
- If a required runtime is unavailable, report the missing requirement. Do not work around it by downloading or compiling a runtime, or by writing a custom runtime or test runner.

## Python

### Naming

- Do not prefix declaration names (constants, variables, functions, classes, fields, etc.) with underscores, including non-public declarations. Preserve internal underscores in `snake_case`, Python special names (e.g., `__name__`, `__init__`), and library-defined attributes (e.g., `argparse`'s `_actions`).
- Name functions with a verb that describes the action they perform.

### Code style

- Do not introduce blank lines between import statements.
- Do not put blank lines in functions shorter than 20 lines.
- Use comprehensions only when they remain easy to read. Use an explicit loop for multi-step logic or side effects.
- Prefer pure functions unless an impure implementation is considerably simpler. Pure functions depend only on their arguments and have no side effects.
- Use `pathlib.Path` for filesystem paths instead of manually manipulating path strings.

### Error handling

- Raise or propagate unexpected errors immediately. Handle a failure only when it is anticipated and the operation defines an appropriate recovery or fallback.
- For example, if `git` cannot run because the executable is missing, propagate the error immediately. If fetching a page fails and that failure is anticipated, handle it according to the operation's intended behavior.

### Type annotations

- Add type annotations whenever the type is straightforward, especially for primitives, standard containers, and small unions. An annotation may be omitted when expressing it accurately would be disproportionately complex or would make the code harder to understand.
- Do not introduce a class solely to express a type annotation. A class is appropriate when the implementation needs it for runtime behavior, such as parsing or validation.
- Annotate module-level variables when their type is not obvious from the assigned value.
- Keep third-party library stubs faithful to the upstream API. Do not add application-specific properties or members to them, including project-maintained copies. Express application-specific type assumptions at their use sites instead.

### Documentation and comments

- Give every top-level declaration a concise, friendly comment describing what it does, even if it has a docstring. Use multiple lines when helpful.
- Always explain impure functions in comments, including their external dependencies and side effects, such as I/O or mutation of arguments or shared state.
- Never add docstrings unless explicitly requested.
- Document non-public code, parameters, return values, and exceptions only when they are not obvious.

### Prose and messages

- Use normal sentence capitalization and punctuation for user-facing prose. Start error messages, exception messages, and contextual text added when chaining exceptions (for example, with `raise ... from ...`) with lowercase and omit trailing punctuation so chained errors read naturally. Preserve conventional capitalization for technical terms and identifiers, such as UTF-8, HTTP, JSON, and I/O.
- Write numbers directly next to abbreviated units (for example, 2.34s and 100ms).

### Validation

- Format all changed Python files, including tests, with `autopep8 --in-place --indent-size=2 --max-line-length=100 PYTHON_FILE1 PYTHON_FILE2 ...`.
- After formatting, type-check all changed non-test Python files with `pyright --project pyrightconfig.json PYTHON_FILE1 PYTHON_FILE2 ...`. Exclude files matching `**/test_*.py`, `**/*_test.py`, and `**/tests/**`.
- Run both commands from the repository root with explicit paths to the applicable changed files.

## Just

### Recipes and formatting

- Use two spaces per indentation level in `justfile` files; never use tabs.
- In `justfile` files, target 80 columns and hard-wrap lines at 100 columns.
- Treat `just` as a command runner, not a build system. Prefer simple, explicit recipes over clever shell code or dense expressions.
- The first comment line encountered directly above a recipe name (such as `build:`) or one of its attributes (such as `[confirm]`) is its doc comment, displayed by `just -l`. Use sentence case, omit the final full stop, and keep the comment text to 60 characters or fewer.
- Only when requested, add multiline explanatory comments above the doc comment, using proper casing and punctuation.
- Unless configured to list recipes by default, `just` without a recipe runs the recipe marked `[default]`, or the first recipe otherwise. Preserve the existing default behavior unless intentionally changing it.
- Each line of a normal shell recipe runs in a separate shell process. Do not rely on `cd`, variables, functions, traps, or other process-local state carrying over between lines.
- Keep state changes needed by a single command on the same line, such as `cd subdir && command`. Use a shebang or script recipe when several commands must share shell state.
- Avoid changing the global shell unless the entire `justfile` is intended to use it; prefer local or platform-specific configuration when practical.
- Quote interpolated values appropriately for the selected shell and allowed values. For arbitrary arguments, prefer quoted positional arguments (`"$1"`, `"$@"`) with `[positional-arguments]`, or exported parameters (`$name`) referenced as `"$name"`.

### Invoking sub-project recipes

- Prefer `just <dir>/<recipe>` (for example, `just frontend/build`) over `(cd <dir> && just ...)` when invoking another sub-project's `justfile`.
- Use `just <dir>/` (for example, `just frontend/`) to run that sub-project's default recipe.

### Validation

- Run validation commands against the changed `justfile`, using `--justfile <path>` when necessary. Run `just --list` to confirm the file parses and intended public recipes are discoverable.
- Run `just --fmt --check` when the repository uses canonical formatting and the installed version supports it.
- For changed user-facing parameterized recipes, inspect `just --usage <recipe>` when supported; otherwise, use `just --show <recipe>`.
