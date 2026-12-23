//! Lab-only HTTP/3 to the pinned App Engine's private HTTP/1.1 listener.
use std::error::Error;
use std::fs::File;
use std::io::BufReader;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::sync::Arc;
use std::time::Duration;

use bytes::{Buf, Bytes};
use h3::error::{Code, StreamError};
use h3::server::RequestStream;
use http::{HeaderMap, HeaderName, HeaderValue, Method, Request, Response, StatusCode, Uri};
use http_body_util::{BodyExt, Empty, StreamBody, combinators::UnsyncBoxBody};
use hyper::body::Frame;
use hyper_util::client::legacy::{Client, connect::HttpConnector};
use hyper_util::rt::{TokioExecutor, TokioTimer};
use quinn::crypto::rustls::QuicServerConfig;
use tokio::signal::unix::{SignalKind, signal};
use tokio::sync::{Semaphore, watch};
use tokio::task::JoinSet;

type BoxError = Box<dyn Error + Send + Sync>;
type UpstreamBody = UnsyncBoxBody<Bytes, StreamError>;
type Upstream = Client<HttpConnector, UpstreamBody>;
type H3Stream = RequestStream<h3_quinn::BidiStream<Bytes>, Bytes>;

struct Config {
    listen: SocketAddrV4,
    upstream: SocketAddrV4,
    cert: String,
    key: String,
}

impl Config {
    fn read() -> Result<Self, BoxError> {
        let mut args = std::env::args().skip(1);
        let (mut listen, mut upstream, mut cert, mut key) = (None, None, None, None);
        while let Some(name) = args.next() {
            let value = args.next().ok_or("each listener option needs a value")?;
            match name.as_str() {
                "--listen" => listen = Some(value.parse::<SocketAddrV4>()?),
                "--upstream" => upstream = Some(value.parse::<SocketAddrV4>()?),
                "--cert" => cert = Some(value),
                "--key" => key = Some(value),
                _ => return Err("unknown listener option".into()),
            }
        }
        let listen = listen.ok_or("missing private lab listener address")?;
        let upstream = upstream.ok_or("missing loopback Uvicorn address")?;
        if *listen.ip() != Ipv4Addr::new(192, 0, 2, 2)
            || listen.port() != 21443
            || *upstream.ip() != Ipv4Addr::LOCALHOST
            || upstream.port() == 0
            || std::env::var("AE_LAB_SERVER_IP").as_deref() != Ok("192.0.2.2")
        {
            return Err("run only with the isolated App Engine network lab".into());
        }
        Ok(Self {
            listen,
            upstream,
            cert: cert.ok_or("missing lab certificate")?,
            key: key.ok_or("missing lab private key")?,
        })
    }
}

fn quic_config(config: &Config) -> Result<quinn::ServerConfig, BoxError> {
    let mut cert = BufReader::new(File::open(&config.cert)?);
    let mut key = BufReader::new(File::open(&config.key)?);
    let cert = rustls_pemfile::certs(&mut cert).collect::<Result<Vec<_>, _>>()?;
    let key = rustls_pemfile::private_key(&mut key)?.ok_or("missing PEM private key")?;
    let mut tls = rustls::ServerConfig::builder_with_provider(Arc::new(
        rustls::crypto::aws_lc_rs::default_provider(),
    ))
    .with_protocol_versions(&[&rustls::version::TLS13])?
    .with_no_client_auth()
    .with_single_cert(cert, key)?;
    tls.alpn_protocols = vec![b"h3".to_vec()];
    tls.max_early_data_size = 0;
    tls.send_tls13_tickets = 0;
    tls.session_storage = Arc::new(rustls::server::NoServerSessionStorage {});
    let mut server = quinn::ServerConfig::with_crypto(Arc::new(QuicServerConfig::try_from(tls)?));
    let mut transport = quinn::TransportConfig::default();
    transport.max_concurrent_bidi_streams(64_u32.into());
    server.transport_config(Arc::new(transport));
    Ok(server)
}

fn clear_hop_headers(headers: &mut HeaderMap) {
    let named_by_connection = headers
        .get_all("connection")
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(','))
        .filter_map(|name| HeaderName::from_bytes(name.trim().as_bytes()).ok())
        .collect::<Vec<_>>();
    for name in named_by_connection {
        headers.remove(name);
    }
    for name in [
        "connection", "keep-alive", "proxy-connection", "proxy-authenticate",
        "proxy-authorization", "te", "transfer-encoding", "trailer", "upgrade",
    ] {
        headers.remove(name);
    }
}

fn set_upstream_request(
    parts: &mut http::request::Parts,
    upstream: SocketAddrV4,
    peer: &HeaderValue,
) -> Result<(), BoxError> {
    let authority = parts.uri.authority().map(|value| value.as_str()).ok_or("missing authority")?;
    let host = HeaderValue::from_str(authority)?;
    clear_hop_headers(&mut parts.headers);
    for name in [
        "forwarded", "x-forwarded-for", "x-forwarded-proto", "x-forwarded-host",
        "x-forwarded-port", "x-real-ip", "early-data",
    ] {
        parts.headers.remove(name);
    }
    parts.headers.insert("host", host);
    parts.headers.insert("x-forwarded-for", peer.clone());
    parts.headers.insert("x-forwarded-proto", HeaderValue::from_static("https"));
    parts.uri = Uri::builder()
        .scheme("http")
        .authority(upstream.to_string())
        .path_and_query(parts.uri.path_and_query().cloned().ok_or("missing request path")?)
        .build()?;
    parts.version = http::Version::HTTP_11;
    Ok(())
}

async fn forward(
    request: Request<()>,
    stream: H3Stream,
    client: Upstream,
    upstream: SocketAddrV4,
    peer: HeaderValue,
) -> Result<(), BoxError> {
    let (mut out, mut incoming) = stream.split();
    let (mut parts, ()) = request.into_parts();
    if parts.method == Method::CONNECT || set_upstream_request(&mut parts, upstream, &peer).is_err() {
        out.send_response(Response::builder().status(StatusCode::BAD_REQUEST).body(())?).await?;
        incoming.stop_sending(Code::H3_REQUEST_CANCELLED);
        out.finish().await?;
        return Ok(());
    }
    // Poll the H3 receive side through EOF before dropping an empty request.
    // Dropping the unread Quinn half emits a transport STOP_SENDING.
    let length = parts.headers.get("content-length").cloned();
    let body: UpstreamBody = if length.as_ref().is_some_and(|value| value == "0")
        || (length.is_none() && matches!(parts.method, Method::GET | Method::HEAD))
    {
        if incoming.recv_data().await?.is_some() {
            out.send_response(Response::builder().status(StatusCode::BAD_REQUEST).body(())?).await?;
            incoming.stop_sending(Code::H3_REQUEST_CANCELLED);
            out.finish().await?;
            return Ok(());
        }
        Empty::new().map_err(|never| match never {}).boxed_unsync()
    } else {
        // A length-framed Hyper upload may stop polling immediately after the
        // last payload byte. Let Hyper frame the streaming body so the H3
        // receive half always has a chance to observe the client's FIN.
        parts.headers.remove("content-length");
        StreamBody::new(futures_util::stream::try_unfold(incoming, |mut recv| async move {
            match recv.recv_data().await? {
                Some(mut chunk) => {
                    let data = chunk.copy_to_bytes(chunk.remaining());
                    Ok(Some((Frame::data(data), recv)))
                }
                None => Ok(None),
            }
        })).boxed_unsync()
    };
    let response = match client.request(Request::from_parts(parts, body)).await {
        Ok(response) => response,
        Err(_) => {
            out.send_response(Response::builder().status(StatusCode::BAD_GATEWAY).body(())?).await?;
            out.finish().await?;
            return Ok(());
        }
    };
    let (mut parts, mut body) = response.into_parts();
    clear_hop_headers(&mut parts.headers);
    parts.version = http::Version::HTTP_3;
    out.send_response(Response::from_parts(parts, ())).await?;
    while let Some(frame) = body.frame().await {
        match frame {
            Ok(frame) => {
                if let Ok(data) = frame.into_data() {
                    // Stop-sending is observed by the QUIC write. Dropping the
                    // upstream body then tears down the incomplete HTTP/1.1 response.
                    out.send_data(data).await?;
                }
            }
            Err(error) => {
                out.stop_stream(Code::H3_INTERNAL_ERROR);
                return Err(error.into());
            }
        }
    }
    out.finish().await?;
    Ok(())
}

async fn handle_connection(
    connection: quinn::Connection,
    client: Upstream,
    upstream: SocketAddrV4,
    mut stopping: watch::Receiver<bool>,
) -> Result<(), BoxError> {
    let peer = HeaderValue::from_str(&connection.remote_address().ip().to_string())?;
    let mut driver = h3::server::builder()
        .max_field_section_size(32 * 1024)
        .build(h3_quinn::Connection::new(connection))
        .await?;
    let mut requests = JoinSet::new();
    let mut draining = false;
    loop {
        tokio::select! {
            _ = stopping.changed(), if !draining => {
                driver.shutdown(0).await?;
                draining = true;
            }
            _ = requests.join_next(), if !requests.is_empty() => {}
            stream = driver.accept() => {
                let Some(resolver) = stream? else { break };
                let (client, peer) = (client.clone(), peer.clone());
                requests.spawn(async move {
                    let (request, stream) = resolver.resolve_request().await?;
                    forward(request, stream, client, upstream, peer).await
                });
            }
        }
    }
    while requests.join_next().await.is_some() {}
    Ok(())
}

#[tokio::main]
async fn main() -> Result<(), BoxError> {
    let config = Config::read()?;
    let endpoint = quinn::Endpoint::server(quic_config(&config)?, config.listen.into())?;
    let mut connector = HttpConnector::new();
    connector.set_connect_timeout(Some(Duration::from_secs(2)));
    let upstream = Client::builder(TokioExecutor::new())
        .pool_timer(TokioTimer::new())
        .pool_max_idle_per_host(32)
        .retry_canceled_requests(false)
        .build(connector);
    let mut term = signal(SignalKind::terminate())?;
    let (stopping, _) = watch::channel(false);
    let capacity = Arc::new(Semaphore::new(128));
    let mut connections = JoinSet::new();
    loop {
        tokio::select! {
            _ = term.recv() => break,
            _ = connections.join_next(), if !connections.is_empty() => {}
            incoming = endpoint.accept() => {
                let Some(incoming) = incoming else { break };
                let Ok(permit) = capacity.clone().try_acquire_owned() else {
                    incoming.refuse();
                    continue;
                };
                let (client, stopping) = (upstream.clone(), stopping.subscribe());
                connections.spawn(async move {
                    let _permit = permit;
                    let connection = incoming.await?;
                    handle_connection(connection, client, config.upstream, stopping).await
                });
            }
        }
    }
    stopping.send_replace(true);
    let _ = tokio::time::timeout(Duration::from_secs(1), async {
        while connections.join_next().await.is_some() {}
    }).await;
    endpoint.close(quinn::VarInt::from_u32(0x100), b"lab shutdown");
    Ok(())
}
