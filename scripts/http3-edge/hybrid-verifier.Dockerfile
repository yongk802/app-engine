# Build against the TLS observer base described in docs/transport/http3-tls-parity.md.
FROM python:3.15.2-alpine3.23@sha256:32f06114a111c2467804d06194c5584f16804a78cfaf427fb1fcbb0b3391d0f1 AS python
FROM app-engine-http3-tls-observer:local AS client-build
RUN apk add --no-cache build-base=0.5-r3 pkgconf=2.5.1-r0 openssl-dev=3.5.10-r0 \
    nghttp3-dev=1.13.1-r0 nghttp2-dev=1.69.0-r0 zlib-dev=1.4-r0
WORKDIR /build
# Build the same clients against OpenSSL so they can offer X25519MLKEM768.
RUN wget -q https://github.com/ngtcp2/ngtcp2/releases/download/v1.22.1/ngtcp2-1.22.1.tar.xz \
    && echo 'dfd2c68bd64b89847c611425b9487105c46e8447b5c21e6aeb00642c8fbe2ca8  ngtcp2-1.22.1.tar.xz' | sha256sum -c - \
    && tar -xf ngtcp2-1.22.1.tar.xz \
    && cd ngtcp2-1.22.1 \
    && ./configure --prefix=/opt/ngtcp2-openssl --enable-lib-only --with-openssl --disable-shared \
    && make -j4 \
    && make install
RUN wget -q https://curl.se/download/curl-8.23.0.tar.xz \
    && echo '8dadd7d2536a314f982ad05a651b713f426bf7d02cc2c76cffb9796f2218e6c5  curl-8.23.0.tar.xz' | sha256sum -c - \
    && tar -xf curl-8.23.0.tar.xz \
    && cd curl-8.23.0 \
    && ./configure --prefix=/opt/hybridcurl --disable-shared --with-openssl \
        --with-ngtcp2=/opt/ngtcp2-openssl --with-nghttp3 --with-nghttp2 --with-zlib \
        --without-libpsl --without-brotli --without-zstd --without-libidn2 \
    && make -j4 \
    && make install

FROM app-engine-http3-tls-observer:local
COPY --from=python /usr/local /usr/local
COPY --from=client-build /opt/hybridcurl/bin/curl /usr/local/bin/curl
ENV LD_LIBRARY_PATH=/usr/local/lib:/opt/h3curl/lib
COPY requirements.txt /build/requirements.txt
RUN /usr/local/bin/python3.15 -m venv /opt/hybrid-venv \
    && /opt/hybrid-venv/bin/python -m pip install --require-hashes --only-binary=:all: -r /build/requirements.txt \
    && /opt/hybrid-venv/bin/python -m pip install --only-binary=:all: pytest==9.2.0 pytest-asyncio==1.5.0 \
    && /opt/hybrid-venv/bin/python -c 'import ssl; ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).set_groups("X25519MLKEM768")' \
    && curl -V | grep -q HTTP3
