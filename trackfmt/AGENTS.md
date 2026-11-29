# Repository Guidelines

## Hard restrictions

- Use Git only for read-only inspection. Never run any Git operation that writes or changes repository state, including staging, committing, amending, rebasing, merging, resetting, restoring, checking out, switching, creating or deleting branches or tags, modifying remotes or configuration, or pushing.
- Never download binaries from the internet, under any circumstances.
- Never download source code from the internet to build a binary or runtime, including Node.js or Python.
- Download, install, or retain packages, dependencies, or type definitions only when the user explicitly requests them. This applies to every language ecosystem, including but not limited to Node.js, Python, and Rust. A request to implement, run, or test something does not implicitly authorize dependency downloads. Explicit permission does not override the download prohibitions above.
- If a required runtime is unavailable, report the missing requirement. Do not work around it by downloading or compiling a runtime, or by writing a custom runtime or test runner.

## Python

### Naming

- Prefix non-public implementation details with a single underscore. Do not use double-leading-underscore names unless name mangling is required.
- Name functions with a verb that describes the action they perform.

### Code style

- Do not introduce blank lines between import statements.
- Do not put blank lines in functions shorter than 20 lines.
- Use comprehensions only when they remain easy to read. Use an explicit loop for multi-step logic or side effects.
- Prefer pure functions unless an impure implementation is considerably simpler. Pure functions depend only on their arguments and have no side effects.
- Use `pathlib.Path` for filesystem paths instead of manually manipulating path strings.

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
