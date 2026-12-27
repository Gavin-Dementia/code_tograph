# 006. Possible callers through a base class

> [index](README.md) · previous: [005](005-viewer.md) · next: [007](007-readme-and-docs.md) · Status: planned · checked against 0.3.5

**Problem.** A call through a base class is linked to the base declaration
only ([limits](../limits.md)). `callers` of an override can miss it, and
`unused` can list an override that does run.

**Decision.** Record which method overrides which. `callers` of an override
also lists the calls made through the base method, marked "possible", since
only running the program tells which override is called. `unused` leaves those
overrides out.

**Done when**

- `callers` of a derived class's `draw()` lists the calls through the base
  class, marked "possible";
- `unused` does not list such an override.

**Why after 004 and 005.** The renderer has one `override`, the Vulkan
examples about 43. Engine-like projects need this more.
