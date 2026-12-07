#pragma once
typedef int VkResult;
VkResult vkCmdDraw(int vertexCount);
typedef void (*PFN_vkCmdTraceRaysKHR)(int width, int height);
