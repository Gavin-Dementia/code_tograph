# 005. Three changes to the viewer

> [index](README.md) · previous: [004](004-real-project-benchmark.md) · next: [006](006-virtual-calls.md) · Status: planned · checked against 0.3.5

**Problem.** A good viewer keeps labels apart, gets from a finding to the line
of code quickly, and needs no translating in the head. All three fall short.

| Now | Decision | Done when |
|---|---|---|
| The toolbar floats over the graph (`#bar` in `viewer.html`); when it wraps, its text covers boxes | give the toolbar its own row | no text overlaps at 1366x768 and 1920x1080 |
| Only a function's definition can be opened. The graph has the line of every call (`sites`), but `html_view.py` does not pass it to the page | show the line beside each call in the side panel; a click opens it | at most two clicks from seeing a call to its line |
| Formulas are shown as LaTeX source | convert them to MathML during the build, so the browser draws them | fractions, roots and subscripts show with no network |

**Why MathML.** [Current browsers support it](https://web-platform-dx.github.io/web-features-explorer/features/mathml),
so the page stays one offline file with no TeX renderer in it. The cost is one
more dependency, [latex2mathml](https://pypi.org/project/latex2mathml/) (MIT).
