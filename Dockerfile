FROM python:3.12-slim-bookworm
ARG PANDAS_VERSION
RUN python -m pip install --no-cache-dir --only-binary=:all: numpy==2.2.6 pandas==$PANDAS_VERSION matplotlib==3.8.4 packaging==25.0 python-dateutil==2.9.0.post0
ENV MPLBACKEND=Agg MPLCONFIGDIR=/tmp/mpl HOME=/tmp
