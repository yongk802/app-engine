/*
 * Synchronous filter observations for the networkless P04 guest only.
 * No request bytes, identifiers, file names, or key material leave a callback.
 * The log is a bounded, pre-opened file on the guest's private tmpfs.
 */
#include <ngx_config.h>
#include <ngx_core.h>
#include <ngx_http.h>
#include <linux/sockios.h>
#include <sys/ioctl.h>

#define MAX_EVENTS 65536u
#define MAX_CHAIN 64u

enum phase { REQUEST = 1, HEADER, RESPONSE, FINISH };
typedef struct { unsigned state, unread, unsent, outq, pending, rmem, wmem, drops;
                 uint64_t received; } tcp_t;
typedef struct { unsigned buffered, ready, any; size_t rbio, wbio; } tls_t;
typedef struct { tcp_t left, right; tls_t tls; int present; } side_t;
typedef struct { unsigned id; } request_t;

static ngx_open_file_t *trace;
static ngx_http_request_body_filter_pt next_request;
static ngx_http_output_header_filter_pt next_header;
static ngx_http_output_body_filter_pt next_body;
static unsigned events, requests, errors;
extern ngx_module_t ngx_http_p04_module;

static uint64_t
now_ns(void)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) != 0) {
        errors++;
        return 0;
    }
    return (uint64_t)t.tv_sec * 1000000000ull + t.tv_nsec;
}

/* Match the TCP_INFO and SK_MEMINFO layouts calibrated in this arm64 guest. */
static int
tcp_read(int fd, tcp_t *v)
{
    unsigned char info[256];
    uint32_t mem[9];
    socklen_t n = sizeof(info), m = sizeof(mem);
    int in, unsent, out;
    if (getsockopt(fd, IPPROTO_TCP, TCP_INFO, info, &n) != 0 || n < 148
        || ioctl(fd, FIONREAD, &in) != 0 || ioctl(fd, SIOCOUTQNSD, &unsent) != 0
        || ioctl(fd, SIOCOUTQ, &out) != 0 || in < 0 || unsent < 0 || out < 0
        || getsockopt(fd, SOL_SOCKET, SO_MEMINFO, mem, &m) != 0 || m < sizeof(mem))
    {
        return -1;
    }
    v->state = info[0];
    memcpy(&v->received, info + 128, 8);
    memcpy(&v->pending, info + 144, 4);
    v->unread = in;
    v->unsent = unsent;
    v->outq = out;
    v->rmem = mem[0];
    v->wmem = mem[5];
    v->drops = mem[8];
    return 0;
}

static int
read_side(ngx_connection_t *c, side_t *side)
{
    ngx_buf_t *buf;
    SSL *ssl;
    int ready;
    if (!c || c->fd < 0 || !c->ssl || !c->ssl->handshaked) {
        return 0;
    }
    ssl = c->ssl->connection;
    if (!ssl || !SSL_get_rbio(ssl) || !SSL_get_wbio(ssl)
        || tcp_read(c->fd, &side->left) != 0)
    {
        return -1;
    }
    /* This worker cannot consume a chain or drive the SSL object mid-hook. */
    buf = c->ssl->buf;
    if (buf && buf->start && buf->pos && buf->last) {
        if (buf->last < buf->pos || buf->last > buf->end || buf->pos < buf->start) {
            return -1;
        }
        side->tls.buffered = buf->last - buf->pos;
    }
    ready = SSL_pending(ssl);
    if (ready < 0) {
        return -1;
    }
    side->tls.ready = (unsigned)ready;
    side->tls.any = SSL_has_pending(ssl) != 0;
    side->tls.rbio = BIO_ctrl_pending(SSL_get_rbio(ssl));
    side->tls.wbio = BIO_ctrl_wpending(SSL_get_wbio(ssl));
    side->present = 1;
    return tcp_read(c->fd, &side->right);
}

#define TCP_FORMAT "[%u,%llu,%u,%u,%u,%u,%u,%u,%u]"
#define TCP_ARGS(v) (v).state, (unsigned long long)(v).received, (v).unread, \
    (v).unsent, (v).outq, (v).pending, (v).rmem, (v).wmem, (v).drops

static int
encode(char *out, size_t capacity, side_t *s)
{
    int n;
    if (!s->present) {
        n = snprintf(out, capacity, "[]");
    } else {
        n = snprintf(out, capacity, "[" TCP_FORMAT ",[%u,%u,%u,%zu,%zu]," TCP_FORMAT "]",
                     TCP_ARGS(s->left), s->tls.buffered, s->tls.ready, s->tls.any,
                     s->tls.rbio, s->tls.wbio, TCP_ARGS(s->right));
    }
    return n < 0 || (size_t)n >= capacity ? -1 : 0;
}

static int
range_bytes(ngx_chain_t *in, off_t *mem, off_t *file)
{
    unsigned links = 0;
    for (; in; in = in->next) {
        ngx_buf_t *b = in->buf;
        if (++links > MAX_CHAIN || !b) {
            return -1;
        }
        if (ngx_buf_in_memory(b)) {
            if (!b->pos || !b->last || b->last < b->pos) {
                return -1;
            }
            *mem += b->last - b->pos;
        } else if (b->in_file) {
            if (b->file_last < b->file_pos) {
                return -1;
            }
            *file += b->file_last - b->file_pos;
        }
    }
    return 0;
}

static void
emit(char *line, int n, size_t capacity)
{
    if (n <= 0 || (size_t)n >= capacity || write(trace->fd, line, (size_t)n) != n) {
        errors++;
    }
}

static void
capture(ngx_http_request_t *r, enum phase phase, ngx_chain_t *in)
{
    char line[1024], pub[384], priv[384];
    side_t front = {0}, back = {0};
    uint64_t start, stop;
    off_t mem = 0, file = 0, stored = 0;
    request_t *ctx;
    int n;
    if (!trace || r != r->main || r->method != NGX_HTTP_POST
        || r->uri.len != sizeof("/api/mcp") - 1
        || ngx_strncmp(r->uri.data, "/api/mcp", r->uri.len)
        || r->headers_in.content_length_n <= 0)
    {
        return;
    }
    if (events >= MAX_EVENTS || errors) {
        errors = 1;
        return;
    }
    ctx = ngx_http_get_module_ctx(r, ngx_http_p04_module);
    if (!ctx) {
        ctx = ngx_palloc(r->pool, sizeof(request_t));
        if (!ctx) {
            errors++;
            return;
        }
        ctx->id = ++requests;
        ngx_http_set_ctx(r, ctx, ngx_http_p04_module);
    }

    start = now_ns();
    if (range_bytes(in, &mem, &file) || read_side(r->connection, &front)) {
        errors++;
        return;
    }
    if (phase == HEADER && r->upstream) {
        ngx_http_upstream_t *u = r->upstream;
        if (u->buffer.pos && u->buffer.last && u->buffer.last >= u->buffer.pos) {
            mem = u->buffer.last - u->buffer.pos;
        }
        if (read_side(u->peer.connection, &back)) {
            errors++;
            return;
        }
    }
    if ((phase == REQUEST || phase == HEADER) && r->request_body && r->request_body->temp_file) {
        stored = r->request_body->temp_file->offset;
    }
    stop = now_ns();
    if (encode(pub, sizeof(pub), &front) || encode(priv, sizeof(priv), &back)) {
        errors++;
        return;
    }
    n = snprintf(line, sizeof(line), "[%u,%u,%u,%u,%lld,%llu,%llu,[%lld,%lld,%lld],%s,%s]\n",
                 ++events, ctx->id, (unsigned)phase, (unsigned)r->headers_out.status,
                 (long long)r->headers_in.content_length_n, (unsigned long long)start,
                 (unsigned long long)stop, (long long)mem, (long long)file,
                 (long long)stored, pub, priv);
    emit(line, n, sizeof(line));
}

static void
observe(ngx_http_request_t *r, enum phase phase, ngx_chain_t *in)
{
    int saved = errno;
    capture(r, phase, in);
    errno = saved;
}

static ngx_int_t
input(ngx_http_request_t *r, ngx_chain_t *in)
{
    observe(r, REQUEST, in);
    return next_request(r, in);
}

static ngx_int_t
header(ngx_http_request_t *r)
{
    observe(r, HEADER, NULL);
    return next_header(r);
}

static ngx_int_t
output(ngx_http_request_t *r, ngx_chain_t *in)
{
    observe(r, RESPONSE, in);
    return next_body(r, in);
}

static ngx_int_t
finish(ngx_http_request_t *r)
{
    observe(r, FINISH, NULL);
    return NGX_OK;
}

static void
seal(ngx_cycle_t *cycle)
{
    char line[128];
    int n;
    if (trace && ngx_process == NGX_PROCESS_WORKER) {
        n = snprintf(line, sizeof(line), "[0,%u,%u,%u]\n", events, requests, errors);
        emit(line, n, sizeof(line));
    }
}

static ngx_int_t
install(ngx_conf_t *cf)
{
    ngx_http_core_main_conf_t *cmcf;
    ngx_http_handler_pt *handler;
    if (!trace) {
        return NGX_OK;
    }
    cmcf = ngx_http_conf_get_module_main_conf(cf, ngx_http_core_module);
    handler = ngx_array_push(&cmcf->phases[NGX_HTTP_LOG_PHASE].handlers);
    if (handler == NULL) {
        return NGX_ERROR;
    }
    *handler = finish;
    next_request = ngx_http_top_request_body_filter;
    ngx_http_top_request_body_filter = input;
    next_header = ngx_http_top_header_filter;
    ngx_http_top_header_filter = header;
    next_body = ngx_http_top_body_filter;
    ngx_http_top_body_filter = output;
    return NGX_OK;
}

static char *
configure(ngx_conf_t *cf, ngx_command_t *cmd, void *conf)
{
    ngx_str_t *args = cf->args->elts;
    if (trace) {
        return NGX_CONF_ERROR;
    }
    trace = ngx_conf_open_file(cf->cycle, &args[1]);
    return trace ? NGX_CONF_OK : NGX_CONF_ERROR;
}

static ngx_command_t commands[] = {
    { ngx_string("p04_queues"), NGX_HTTP_MAIN_CONF|NGX_CONF_TAKE1, configure, 0, 0, NULL },
    ngx_null_command
};

static ngx_http_module_t context = { NULL, install, NULL, NULL, NULL, NULL, NULL, NULL };

ngx_module_t ngx_http_p04_module = {
    NGX_MODULE_V1, &context, commands, NGX_HTTP_MODULE,
    NULL, NULL, NULL, NULL, NULL, seal, NULL, NGX_MODULE_V1_PADDING
};
