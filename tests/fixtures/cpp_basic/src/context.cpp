#include "context.h"
#include "util.h"

void RayTracingResources::buildBlas(int count) {
    (void)twice(count);
}

int RenderSettings::samples() const { return 4; }

RayTracingResources& VulkanContext::rt() { return rt_; }
RenderSettings& VulkanContext::settings() { return settings_; }

void VulkanContext::buildAll() {
    rt().buildBlas(settings().samples());
}

int applyTwice(int v) {
    auto step = [](int x) { return twice(x); };
    return step(step(v));
}

namespace {
struct Pair { int a; int b; };
int hidden(int v) { return v; }
}

int copyPair(int v) {
    Pair p{v, v};
    Pair q{0, 0};
    q = p;
    return hidden(q.a);
}
