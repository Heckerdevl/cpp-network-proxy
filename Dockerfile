FROM gcc:14-bookworm AS build
WORKDIR /src
COPY include/ include/
COPY src/ src/
# Keep the compiler's C++ runtime with the binary across build/runtime stages.
RUN g++ -O3 -DNDEBUG -std=c++17 -pthread -Iinclude src/*.cpp \
    -static-libstdc++ -static-libgcc -o /proxy

FROM debian:bookworm-slim
WORKDIR /app
COPY --from=build /proxy ./proxy
COPY config/server.conf config/blocked.txt ./config/
RUN mkdir logs && chown 65532:65532 logs
USER 65532:65532
ENTRYPOINT ["/app/proxy"]
