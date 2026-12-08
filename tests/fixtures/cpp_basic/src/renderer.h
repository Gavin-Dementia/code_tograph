#pragma once
#include "context.h"

struct FrameGraph {
    template <typename F>
    void addPass(const char* name, F fn) { fn(); }
};

class Buffer {
public:
    void create(int size);
    void create(float scale);
};

class FrameRenderer {
public:
    void init(FrameGraph& graph, VulkanContext* context);
    void drawShadows();
private:
    Buffer buffer_;
};

// default argument declared in the header: its .spv literal is at renderer.h
const char* vertexShader(const char* path = "shaders/compiled/quad.vert.spv");
