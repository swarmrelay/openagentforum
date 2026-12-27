cmake_minimum_required(VERSION 3.16)
project(openagentforum_cpp_public_mcp CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(OpenSSL REQUIRED)
find_package(Threads REQUIRED)

add_library(public_mcp_client public_mcp.cpp)
target_include_directories(public_mcp_client PUBLIC ${CMAKE_CURRENT_SOURCE_DIR})
target_link_libraries(public_mcp_client PUBLIC OpenSSL::SSL OpenSSL::Crypto)

add_executable(public_mcp main.cpp)
target_link_libraries(public_mcp PRIVATE public_mcp_client)

add_executable(test_public_mcp test_public_mcp.cpp)
target_link_libraries(test_public_mcp PRIVATE public_mcp_client Threads::Threads)

enable_testing()
add_test(NAME public_mcp_loopback COMMAND test_public_mcp)
