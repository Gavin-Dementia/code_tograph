# 007. README and docs match the tool

> [index](README.md) · previous: [006](006-virtual-calls.md) · next: [008](008-unity-cuda-csharp.md) · Status: partly done · checked against 0.3.5

**Problem.** Some of the text is behind the code, and the README does not show
what sets the tool apart: the path from C++ to a shader to its formula.

**Done**

- `CHANGELOG.md` exists, a few lines per version.
- `limits.md` says that a file compiled by several targets is read once.

**Still to do**

- README: make the first screenshot show C++ -> shader -> formula; none of the
  three does now.
- README: move "code_tograph or graphify?" out. [Setup](../setup.md#code_tograph-and-graphify)
  already has it, and it means nothing to a new visitor.
- README: "templates ... land on the right function" needs its exception:
  calls in a template that depend on its type (`t.draw()`) have no target.
- `changes.py`: the text at the top says deleted functions are not listed
  against a git ref. They are.

**Done when** someone who has never used the tool can say, from the README
alone, how it differs from others, and sees a graph of their own project
within 10 minutes.
