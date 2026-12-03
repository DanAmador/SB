# Typed hub modules

The hub's Python (`skills/sb/scripts`) is checked by pyright with every engine ticket: `pnpm typecheck` runs
the TypeScript check, then pyright in **basic** mode over the whole folder (`pyrightconfig.json`). Basic mode
must stay at zero errors. A module is moved to the **stricter level** one at a time, by the line at its top.

## The opt-in: copy this as the module's first line

```python
# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
```

It lives in the module's own file, never in a shared list, so tickets typing different modules never touch the
same path. `tests/test_typed.py` finds the modules that carry it, character for character.

## The stricter level

- Every def, nested ones and methods too, annotates each parameter (`self` and `cls` aside) and its return
  (`-> None` included). Pyright checks the parameters; `tests/test_typed.py` checks the returns.
- No bare `dict`, `list`, `set`, `tuple`: give the type arguments.
- A dict shape **the module owns** (it builds it, or it is the one that defines its keys) is a `TypedDict`
  named in that module, with a line on what it is.
- A dict shape **another module owns** is read as `Mapping[str, Any]` (or `dict[str, Any]` where it is
  changed) until that module is typed and exports its `TypedDict`.
- `from __future__ import annotations` under the docstring, so `X | None` costs nothing at import.
- Change signatures, not behaviour: when a type cannot say what the code knows (a value that is `str` only
  when `shell=True`), write `Any` and a comment saying why, rather than restructure the code.

## Silencing basic mode

An error in basic mode that the code already guards against is silenced on its line, with the rule named:
`# pyright: ignore[reportOptionalMemberAccess]`. A real bug is fixed when the fix is one line and a test shows it;
otherwise it gets a ticket, and its ignore names the number: `# pyright: ignore[reportCallIssue]  # ticket NNN`.

## Before and after, from hub_base

A dict shape hub_base owns, named:

```python
# before
def _recording(checks):
    ...
        checks.append({"cmd": cmd, "code": r.returncode, "secs": round(time.time() - began, 1), "tail": ...})

# after
class CheckRecord(TypedDict):
    """One check a ticket's verdict ran, as _recording keeps it and the report's `## Hub checks` shows it."""
    cmd: str
    code: int | None  # None: it timed out
    secs: float
    tail: str  # its last CHECK_TAIL output lines


def _recording(checks: list[CheckRecord]) -> Callable[..., subprocess.CompletedProcess[Any]]:
```

A plain function, every parameter and the return:

```python
# before
def sbmap_call(*args):
def hub_checks_section(passed, reason, sha, checks, report_text, stamp):

# after
def sbmap_call(*args: str) -> tuple[int, str, str]:
def hub_checks_section(passed: bool | None, reason: str, sha: str | None, checks: Sequence[CheckRecord],
                       report_text: str | None, stamp: str) -> str:
```
