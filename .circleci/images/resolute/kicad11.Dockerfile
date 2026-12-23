FROM ubuntu:resolute

ARG DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
  && apt-get install -y \
      ca-certificates \
      git \
      gzip \
      imagemagick \
      librsvg2-2 \
      locales \
      python3-pip \
      software-properties-common \
      ssh \
      tar \
      unzip \
      wget \
      xvfb \
  && rm -rf /var/lib/apt/lists/*

RUN sed -i '/en_US.UTF-8/s/^# //g' /etc/locale.gen \
  && locale-gen

ENV LANG=en_US.UTF-8
ENV LANGUAGE=en_US:en
ENV LC_ALL=en_US.UTF-8

RUN find /usr/lib -maxdepth 2 -type f -name "EXTERNALLY-MANAGED" -delete

# python3-wxgtk4.0 is for the kbplacer dialog, KiCad 11 does not depend on it anymore
RUN add-apt-repository --yes ppa:kicad/kicad-11.0-releases \
  && apt-get update \
  && apt-get install -y --no-install-recommends \
     kicad=11.0.0~rc1~ubuntu26.04.1 \
     kicad-footprints=11.0.0~rc1~ubuntu26.04.1 \
     kicad-symbols=11.0.0~rc1~ubuntu26.04.1 \
     python3-wxgtk4.0 \
  && rm -rf /var/lib/apt/lists/*

# Standalone hatch binary: brings its own Python and dependencies, so it does
# not touch Debian's python3-* packages (pip cannot upgrade those, they have
# no RECORD file).
# Running it once unpacks its runtime at build time instead of on every run.
# HATCH_PYTHON makes environments use the system Python (the one pcbnew is
# built for) instead of a Python downloaded by hatch.
ARG HATCH_VERSION=1.18.2
ENV HATCH_PYTHON=/usr/bin/python3
RUN wget -qO- https://github.com/pypa/hatch/releases/download/hatch-v${HATCH_VERSION}/hatch-x86_64-unknown-linux-gnu.tar.gz \
    | tar -xz -C /usr/local/bin hatch \
  && hatch --version
