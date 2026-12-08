#include "renderer.h"
#include "util.h"
#include <vulkan_fake.h>

void Buffer::create(int size) { (void)twice(size); }
void Buffer::create(float scale) { (void)clampv(scale, 0.0f, 1.0f); }

void FrameRenderer::drawShadows() {
    vkCmdDraw(3);
}

void FrameRenderer::init(FrameGraph& graph, VulkanContext* context) {
    buffer_.create(16);
    buffer_.create(0.5f);
    graph.addPass("ShadowPass", [this] {
        drawShadows();
    });
    graph.addPass("RtPass", [context] {
        context->rt().buildBlas(clampv(2, 0, 8));
    });
    context->buildAll();
}

struct RtFunctions {
    PFN_vkCmdTraceRaysKHR cmdTraceRays = nullptr;
};

void traceFrame(const RtFunctions& fns) {
    fns.cmdTraceRays(64, 64);
}

const char* shaderPath(int i) {
    return i == 0 ? "shaders/compiled/mesh.frag.spv" : "shaders/compiled/missing.vert.spv";
}

const char* vertexShader(const char* path) { return path; }
