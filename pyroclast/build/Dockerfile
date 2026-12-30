# Pyroclast's own Dockerfile, with one change to the source (see "patch" below).
# MIT, Copyright (c) 2026 AlienTekOrigin and the Pyroclast contributors: LICENSE
# in this directory.
# The source comes in as the build context "source", pinned in ../compose.yml.
# After a change of that commit, compare with its Dockerfile.
ARG ROCM_IMAGE=rocm/dev-ubuntu-24.04:10.2.0-full@sha256:21801c0ba1bc4aba31f81ab11fe576c43daa7f2c7f42bac7baaa4d2f75273f86
ARG BASE_IMAGE=ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

FROM ${ROCM_IMAGE} AS base
ENV PYROCLAST_ROCM=/opt/rocm/core-10.2

FROM base AS build
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl -sSfL https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none
WORKDIR /build
COPY --from=source rust-toolchain.toml ./
RUN rustup toolchain install
COPY --from=source . .
# patch: with experts that do not all fit into RAM, Pyroclast keeps at most 1 GiB
# of parked chats whatever --park says. That is less than one full chat of 256K
# tokens, and a chat saved by --keep-chats only comes back if it fits. Raise it
# to 3 GiB; --ram has to leave room for it. Fails the build if the line is no
# longer there.
RUN sed -i 's/opt\.park\.min(1 << 30)/opt.park.min(3 << 30)/' src/engine.rs \
    && grep -q 'opt\.park\.min(3 << 30)' src/engine.rs
ARG CHIPS=
RUN if [ -n "$CHIPS" ]; then export PYROCLAST_CHIPS="$CHIPS"; fi; cargo build --release

# The HIP runtime and what it loads, without compilers and headers.
FROM base AS rocm-runtime
RUN set -e; mkdir -p /runtime$PYROCLAST_ROCM/lib; cd $PYROCLAST_ROCM/lib; \
    cp -a libamdhip64.so* libhsa-runtime64.so* libamd_comgr.so* libhsa-amd-aqlprofile64.so* \
          librocprofiler-register.so* librocm_kpack.so* rocm_sysdeps /runtime$PYROCLAST_ROCM/lib/

FROM ${BASE_IMAGE} AS runtime
ENV PYROCLAST_ROCM=/opt/rocm/core-10.2
# On Linux, Python with Pillow opens the pictures of a chat.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3-pil && rm -rf /var/lib/apt/lists/*
COPY --from=rocm-runtime /runtime/ /
COPY --from=build /build/target/release/pyroclast /usr/local/bin/pyroclast
ENTRYPOINT ["pyroclast"]
