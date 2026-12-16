FROM ubuntu:noble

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

RUN add-apt-repository --yes ppa:kicad/kicad-10.0-releases \
  && apt-get update \
  && apt-get install -y --no-install-recommends \
     kicad=10.0.9~ubuntu24.04.1 \
     kicad-footprints=10.0.9~ubuntu24.04.1 \
     kicad-symbols=10.0.9~ubuntu24.04.1 \
  && rm -rf /var/lib/apt/lists/*

ENV PYTHONPATH="/usr/lib/python3/dist-packages"
