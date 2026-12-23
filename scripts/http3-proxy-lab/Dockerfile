FROM alpine:3.23.3@sha256:25109184c71bdad752c8312a8623239686a9a2071e8825f20acb8f2198c3f659 AS alpine
FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 AS caddy

FROM alpine AS build
RUN apk add --no-cache build-base=0.5-r3 ca-certificates=20261020-r0 pkgconf=2.5.1-r0 \
        python3-dev=3.12.16-r0 py3-pip=25.1.1-r2 py3-setuptools=80.9.0-r2 py3-wheel=0.46.3-r0 \
        gnutls-dev=3.8.14-r0 ngtcp2-dev=1.22.1-r0 nghttp3-dev=1.13.1-r0 nghttp2-dev=1.69.0-r0 zlib-dev=1.4-r0

# Alpine's packaged curl omits HTTP/3. Build the upstream release against
# Alpine's maintained ngtcp2, nghttp3 and GnuTLS, then use that same libcurl from Python.
WORKDIR /build
RUN wget -q https://curl.se/download/curl-8.23.0.tar.xz \
    && echo '8dadd7d2536a314f982ad05a651b713f426bf7d02cc2c76cffb9796f2218e6c5  curl-8.23.0.tar.xz' | sha256sum -c - \
    && tar -xf curl-8.23.0.tar.xz \
    && cd curl-8.23.0 \
    && ./configure --prefix=/opt/h3curl --disable-static --with-gnutls --with-ngtcp2 --with-nghttp3 \
        --with-nghttp2 --with-zlib --without-libpsl --without-brotli --without-zstd --without-libidn2 \
    && make -j4 \
    && make install

ENV LD_LIBRARY_PATH=/opt/h3curl/lib
RUN wget -q https://files.pythonhosted.org/packages/e3/3d/01255f1cde24401f54bb3727d0e5d3396b67fc04964f287d5d473155f176/pycurl-7.45.7.tar.gz \
    && echo '9d43013002eab2fd6d0dcc671cd1e9149e2fc1c56d5e796fad94d076d6cb69ef  pycurl-7.45.7.tar.gz' | sha256sum -c - \
    && PYCURL_CURL_CONFIG=/opt/h3curl/bin/curl-config PYCURL_SSL_LIBRARY=gnutls \
        python3 -m pip wheel --no-deps --no-build-isolation --wheel-dir /build/wheels ./pycurl-7.45.7.tar.gz

COPY incumbent/requirements.txt /build/requirements.txt
RUN python3 -m venv --without-pip /opt/benchmark-venv \
    && python3 -m pip --python /opt/benchmark-venv/bin/python install \
        --require-hashes --only-binary=:all: -r /build/requirements.txt \
    && python3 -m pip --python /opt/benchmark-venv/bin/python install --no-deps /build/wheels/pycurl-*.whl

FROM alpine
RUN apk add --no-cache python3=3.12.16-r0 iproute2=6.17.0-r0 ethtool=6.15-r0 \
        ca-certificates=20261020-r0 openssl=3.5.10-r0 \
        nginx=1.28.3-r12 gnutls=3.8.14-r0 ngtcp2=1.22.1-r0 ngtcp2-gnutls=1.22.1-r0 \
        nghttp3=1.13.1-r0 nghttp2-libs=1.69.0-r0 zlib=1.4-r0
COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
COPY --from=build /opt/h3curl/bin/curl /usr/local/bin/curl
COPY --from=build /opt/h3curl/lib/libcurl.so* /opt/h3curl/lib/
COPY --from=build /opt/benchmark-venv /opt/benchmark-venv
COPY incumbent/ /opt/app-engine-incumbent/
COPY harness/ /opt/http3-proxy-lab/

ENV LD_LIBRARY_PATH=/opt/h3curl/lib
ENV PATH=/opt/benchmark-venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1
RUN curl -V | grep -q HTTP3 \
    && python -c 'import pycurl as c; assert c.version_info()[4] & c.VERSION_HTTP3; print(c.version)' \
    && caddy version \
    && nginx -v
