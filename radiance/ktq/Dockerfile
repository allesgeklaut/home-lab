# syntax=docker/dockerfile:1
# Radiance 2.14.0 plus the KTQ plugin for Muse Glimmer, compiled for the
# RX 9060 XT (gfx1200). The plugin's own downloads are gfx1201 only.
# Source: https://git.stilldeadco.de/ktquant/radiance-ktq (Apache-2.0).
# A plugin build fits exactly one Radiance version: change both pins together.
ARG RADIANCE=stilldeadcode/radiance@sha256:4ffffc0fc6415aedb17a276ee1eb28c2e49bb73b7756714040c02ae59ef571b2

FROM ${RADIANCE} AS radiance

# The ROCm version Radiance 2.14.0 is built with.
FROM rocm/dev-ubuntu-24.04:10.1.0-full@sha256:5ed1362ea542a928651e4c710b44024ebe98870f74159cb70f0265aec8ef0abe AS build
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      cmake ninja-build g++-14 python3 \
 && rm -rf /var/lib/apt/lists/*
ENV ROCM_PATH=/opt/rocm HIP_PATH=/opt/rocm CC=gcc-14 CXX=g++-14
COPY --from=radiance /opt/radiance /opt/radiance

# Release ktq-2.14.0-r0.7.16.
ARG KTQ_COMMIT=e0ac0dfb6d2efb089a23fad33bab7986038bdb35
ADD https://git.stilldeadco.de/ktquant/radiance-ktq.git#${KTQ_COMMIT} /src

# Only what Glimmer needs: the format's kernels, Glimmer's kernels and its model code.
# One compiler takes 2-3 GB of RAM, hence the job limit.
ARG JOBS=6
RUN cmake -S /src -B /build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_PREFIX_PATH=/opt/radiance \
      -DRAD_PLUGIN_INSTALL_HOME=/opt/ktq \
      -DKTQ_GIT_REV=${KTQ_COMMIT} \
      -DKTQ_BUILD_HIP=ON -DKTQ_OOT_GFX12_TARGETS=gfx1200 -DCMAKE_HIP_ARCHITECTURES=gfx1200 \
      -DKTQ_BUILD_KERNELS=ON -DKTQ_BUILD_MUSEGLIMMER=ON \
      -DKTQ_BUILD_QUANT=OFF -DKTQ_BUILD_HEPH=OFF -DKTQ_BUILD_QWEN35=OFF \
      -DKTQ_BUILD_QWEN4=OFF -DKTQ_BUILD_QWEN4_PREFILL_KERNELS=OFF \
      -DKTQ_BUILD_GEMMA4=OFF -DKTQ_BUILD_BAILING=OFF -DKTQ_BUILD_BAILING_KERNELS=OFF \
      -DKTQ_BUILD_NEMOTRONH=OFF -DKTQ_BUILD_NEMOTRON35_EMBED=OFF \
      -DKTQ_BUILD_NEMOTRON35_DECISION=OFF -DKTQ_BUILD_HY4=OFF -DKTQ_BUILD_RICURSIVE=OFF \
      -DKTQ_BUILD_DEEPSEEK41=OFF -DKTQ_BUILD_NEMOCHONK=OFF \
 && cmake --build /build -j${JOBS}
RUN ctest --test-dir /build -L host --output-on-failure -j${JOBS}
RUN mkdir -p /opt/ktq && cmake --install /build \
 && cp /src/LICENSE /src/NOTICE /opt/ktq/ \
 && test -f /opt/ktq/kernels/ktqi.so \
 && test -f /opt/ktq/kernels/libr4d_museglimmer.so \
 && test -f /opt/ktq/architectures/museglimmer_ktq.so

FROM ${RADIANCE}
COPY --from=build /opt/ktq /opt/ktq
ENV RADIANCE_HOME=/opt/ktq:/opt/radiance/share/radiance
# Fails the build if Radiance cannot load the plugin.
RUN ["/opt/radiance/bin/rad-info", "--plugins"]
