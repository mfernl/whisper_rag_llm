# Python typing: type hints, mypy and protocols: theory notes

Study notes for interviews, built from spec 005 T2 (`app/embeddings.py`, the `Embedder` protocol). Each section ends with the questions it answers.

## 1. Type hints

- A **type hint** is a note in the code saying what type a value should be ([PEP 484](https://peps.python.org/pep-0484/)):

  ```python
  def embed_texts(embedder: Embedder, texts: list[str]) -> np.ndarray:
  ```

  "`texts` should be a list of strings; the function returns a numpy array."
- **Python ignores them at runtime.** `embed_texts(fake, 42)` still runs and fails later, inside `encode`, not at the hint.
- They are for **people and tools**: readers know what to pass without reading the body; the editor (VS Code with Pylance) underlines mistakes and autocompletes; type checkers (section 2) check the whole project.
- A hint names a **type**, not a function that makes values: `np.ndarray` (the array type), not `np.array` (a function that creates arrays; `type(np.array([1]))` is `numpy.ndarray`).
- A precise hint documents a real trap: `encode("hello")` (one `str`) returns one 1-D vector, `encode(["hello"])` returns a 2-D table. `texts: list[str]` says which one the code expects.

Answers: *What is a type hint? Does Python check it? Who uses it?*

## 2. mypy: a static type checker

- **mypy** reads the code **without running it** and checks that the types fit together ([mypy docs](https://mypy.readthedocs.io/en/stable/getting_started.html)):

  ```
  embed_texts(embedder, "hello")
  error: Argument 2 has incompatible type "str"; expected "list[str]"
  ```

- It complements tests: tests check the paths they run, mypy checks every call in the code, including the ones no test runs. Teams often run it in CI next to pytest.
- This project does not run mypy yet (2026-12-17); the hints are checked only by the editor. Adding it to CI would be a separate, small decision.

Answers: *What is mypy? How is it different from tests?*

## 3. Protocols: structural typing

- A `typing.Protocol` describes a **shape**: "anything that has these methods" ([Python docs](https://docs.python.org/3/library/typing.html#typing.Protocol), [PEP 544](https://peps.python.org/pep-0544/)). Classes do not inherit from it: an object matches by having the methods. This is **structural typing**, the checkable form of duck typing ("if it quacks like a duck…"). The usual alternative, **nominal typing**, matches by inheritance (`class Fake(Base)`).
- The body of a protocol method is a literal `...`: it only describes the shape.

### Why `Embedder` is a protocol

The three options for the `embedder` parameter of `embed_texts`:

| Hint | Problem |
|---|---|
| `embedder: SentenceTransformer` | Only the real MiniLM fits: the test fake is flagged by the editor and mypy (although it works), and the ingestion code is tied to one library. |
| `embedder` (no hint) | Nothing is checked; the reader has to guess what `embedder` must do. |
| `embedder: Embedder` (protocol) | Anything with a matching `encode` fits: the real model and `FakeEmbedder`, neither inheriting from anything. |

SOLID ([Wikipedia](https://en.wikipedia.org/wiki/SOLID)):
- **D, dependency inversion:** the ingestion code depends on a small abstraction (`Embedder`), not on a library (`SentenceTransformer`). This is what lets CI run without downloading MiniLM.
- **I, interface segregation:** the protocol asks for the one method the code uses, not the whole `SentenceTransformer` API (about 15 parameters on `encode` alone).

Same idea as Whisper in spec 003: `app.state.model` is "whatever `load_whisper_model()` returned", so tests swap in a fake. The protocol writes that contract down.

### Matching is strict about how parameters can be passed

Checked with mypy on 2026-12-17 (sentence-transformers 6.3.0):

```python
def encode(self, texts: list[str], batch_size: int, normalize_embeddings: bool) -> np.ndarray: ...
```

matches **neither** object:
- `FakeEmbedder.encode(self, texts, **kwargs)` accepts `batch_size` only **by name** (through `**kwargs`); the protocol says it may also be passed **by position**.
- `SentenceTransformer.encode` names its first parameter `inputs`, not `texts`; the protocol says `texts=` may be passed **by name**.

Both match once the protocol says exactly how `embed_texts` calls it:

```python
def encode(self, texts: list[str], /, *, batch_size: int, normalize_embeddings: bool) -> np.ndarray: ...
```

- `/` ends the **positional-only** parameters: `texts` is always passed by position, so its name does not matter ([PEP 570](https://peps.python.org/pep-0570/)).
- `*` starts the **keyword-only** parameters: `batch_size` and `normalize_embeddings` are always passed by name ([PEP 3102](https://peps.python.org/pep-3102/)).

### Checking at runtime

- `@runtime_checkable` lets `isinstance(obj, Embedder)` work, but it only checks that the method **exists**, not its parameters or types ([Python docs](https://docs.python.org/3/library/typing.html#typing.runtime_checkable)). The full check (section above) needs a static checker.

Answers: *What is a Protocol? Structural vs nominal typing? Why not a base class or the concrete type? Which SOLID principles does it serve? What do `/` and `*` mean in a signature?*
