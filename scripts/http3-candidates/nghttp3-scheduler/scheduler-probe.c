/* Check how the linked nghttp3 schedules a short request next to an upload. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <nghttp3/nghttp3.h>

#define HEADER(name_, value_) \
    { (uint8_t *)(name_), (uint8_t *)(value_), sizeof(name_) - 1, sizeof(value_) - 1, 0 }

static nghttp3_ssize upload_data(nghttp3_conn *conn, int64_t stream_id,
                                 nghttp3_vec *vectors, size_t count, uint32_t *flags,
                                 void *conn_data, void *stream_data)
{
    static uint8_t chunk[65536];
    (void)conn;
    (void)stream_id;
    (void)conn_data;
    (void)stream_data;
    assert(count > 0);
    vectors[0].base = chunk;
    vectors[0].len = sizeof(chunk);
    *flags |= NGHTTP3_DATA_FLAG_EOF;
    return 1;
}

int main(int argc, char **argv)
{
    const nghttp3_info *version = nghttp3_version(0);
    assert(argc == 3 && version && strcmp(version->version_str, argv[1]) == 0);

    nghttp3_conn *conn = NULL;
    nghttp3_callbacks callbacks = {0};
    nghttp3_settings settings;
    nghttp3_settings_default(&settings);
    assert(nghttp3_conn_client_new(&conn, &callbacks, &settings, NULL, NULL) == 0);
    assert(nghttp3_conn_bind_control_stream(conn, 2) == 0);
    assert(nghttp3_conn_bind_qpack_streams(conn, 6, 10) == 0);

    const nghttp3_nv upload[] = {
        HEADER(":method", "POST"), HEADER(":scheme", "https"),
        HEADER(":authority", "example.test"), HEADER(":path", "/upload"),
    };
    const nghttp3_nv short_request[] = {
        HEADER(":method", "GET"), HEADER(":scheme", "https"),
        HEADER(":authority", "example.test"), HEADER(":path", "/short"),
    };
    nghttp3_data_reader body = {.read_data = upload_data};
    assert(nghttp3_conn_submit_request(conn, 0, upload, 4, &body, NULL) == 0);
    assert(nghttp3_conn_submit_request(conn, 4, short_request, 4, NULL, NULL) == 0);

    size_t upload_wire_bytes = 0;
    int upload_fin = 0, saw_short = 0;
    for (size_t i = 0; i < 128; ++i) {
        int64_t stream_id = -1;
        int fin = 0;
        nghttp3_vec vectors[16];
        nghttp3_ssize count = nghttp3_conn_writev_stream(conn, &stream_id, &fin, vectors, 16);
        assert(count >= 0);
        if (stream_id == 4) {
            saw_short = 1;
            break;
        }
        assert(stream_id >= 0);
        size_t ready_bytes = 0;
        for (nghttp3_ssize j = 0; j < count; ++j)
            ready_bytes += vectors[j].len;
        size_t accepted = ready_bytes > 1200 ? 1200 : ready_bytes;
        assert(nghttp3_conn_add_write_offset(conn, stream_id, accepted) == 0);
        if (stream_id == 0) {
            upload_wire_bytes += accepted;
            upload_fin = fin && accepted == ready_bytes;
        }
    }
    assert(saw_short && upload_wire_bytes > 0);
    const char *observed = upload_fin ? "after-upload-fin" : "after-partial-upload";
    printf("nghttp3=%s first_short_after_upload_stream_bytes=%zu scheduling=%s\n",
           version->version_str, upload_wire_bytes, observed);
    nghttp3_conn_del(conn);
    return strcmp(argv[2], observed) == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}
