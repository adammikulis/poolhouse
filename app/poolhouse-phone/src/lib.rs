//! The phone's part of the app. The webview shows the linked computer's own pages: they are served at
//! `http://computer.localhost/` by asking the Kotlin half (`app/android/phone`) to fetch them over the phone's pinned, signed
//! connection, and their `fetch()` calls go the same way (`shim.js`). Without a link the app shows its own page (`index.html`),
//! which links a computer and runs the model on the phone.

use tauri::plugin::{Builder, TauriPlugin};
use tauri::{Runtime, Url};

/// The scheme of the linked computer's pages, `http://computer.localhost/` on Android.
pub const COMPUTER: &str = "computer";

/// Whether the webview may show `url`: the app's own page, or the linked computer's pages. Anything else (a link a model
/// wrote) stays where it is.
pub fn allowed(url: &Url) -> bool {
    matches!(url.scheme(), "http" | "https")
        && matches!(url.host_str(), Some("tauri.localhost") | Some("computer.localhost"))
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        || url.scheme() == "about" && url.path() == "blank"
        || url.scheme() == "blob"
}

/// Only reading the computer's pages goes through the scheme; anything with a body goes through `fetch()` and the plugin.
pub fn served(method: &str, path: &str) -> bool {
    matches!(method, "GET" | "HEAD") && (path == "/" || path.starts_with("/ui/") || path == "/ui") && !path.contains("..")
}

#[cfg(target_os = "android")]
mod android {
    use base64::Engine;
    use serde::Deserialize;
    use std::collections::BTreeMap;
    use tauri::http::{Response, StatusCode};
    use tauri::plugin::PluginHandle;
    use tauri::{Manager, Runtime, UriSchemeContext, UriSchemeResponder};

    pub struct Native<R: Runtime>(pub PluginHandle<R>);

    #[derive(Deserialize)]
    struct Fetched {
        status: u16,
        #[serde(default)]
        headers: BTreeMap<String, String>,
        #[serde(default)]
        body: String,
    }

    fn plain(status: u16, text: &str) -> Response<Vec<u8>> {
        Response::builder()
            .status(StatusCode::from_u16(status).unwrap_or(StatusCode::BAD_GATEWAY))
            .header("content-type", "text/html; charset=utf-8")
            .body(super::problem_page(text).into_bytes())
            .unwrap()
    }

    pub fn serve<R: Runtime>(ctx: UriSchemeContext<'_, R>, request: tauri::http::Request<Vec<u8>>, responder: UriSchemeResponder) {
        let method = request.method().as_str().to_string();
        let path = request.uri().path_and_query().map(|p| p.as_str().to_string()).unwrap_or_else(|| "/".into());
        let path = if path == "/" { "/ui/".to_string() } else { path };
        if !super::served(&method, request.uri().path()) {
            responder.respond(plain(404, "The app shows only the computer's Poolhouse pages."));
            return;
        }
        let handle = ctx.app_handle().state::<Native<R>>().0.clone();
        tauri::async_runtime::spawn(async move {
            let answer = handle
                .run_mobile_plugin_async::<Fetched>("fetch", serde_json::json!({ "method": method, "path": path }))
                .await;
            let response = match answer {
                Ok(fetched) => {
                    let body = base64::engine::general_purpose::STANDARD.decode(fetched.body).unwrap_or_default();
                    let mut built = Response::builder().status(StatusCode::from_u16(fetched.status).unwrap_or(StatusCode::BAD_GATEWAY));
                    for (name, value) in fetched.headers {
                        built = built.header(name, value);
                    }
                    built.body(body).unwrap_or_else(|_| plain(502, "The computer's answer could not be read."))
                }
                Err(error) => plain(502, &error.to_string()),
            };
            responder.respond(response);
        });
    }
}

/// The page shown when the computer cannot be asked: why, and the way back to the phone's own page.
pub fn problem_page(why: &str) -> String {
    let escaped = why.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    format!(
        "<!doctype html><meta charset=utf-8><meta name=viewport content=\"width=device-width,initial-scale=1\">\
         <title>Poolhouse</title><body style=\"font:16px system-ui;padding:24px;background:#0d131b;color:#e8ecf4\">\
         <h1 style=\"font-size:20px\">The computer did not answer</h1><p>{escaped}</p>\
         <p><a style=\"color:#7dd3fc\" href=\"http://tauri.localhost/\">Back to this phone</a></p>"
    )
}

pub fn init<R: Runtime>() -> TauriPlugin<R> {
    let builder = Builder::new("poolhouse-phone")
        .js_init_script(include_str!("shim.js"))
        .on_navigation(|_, url| allowed(url));
    #[cfg(target_os = "android")]
    let builder = builder
        .register_asynchronous_uri_scheme_protocol(COMPUTER, android::serve)
        .setup(|app, api| {
            use tauri::Manager;
            let handle = api.register_android_plugin("app.poolhouse.phone.bridge", "PhonePlugin")?;
            app.manage(android::Native(handle));
            Ok(())
        });
    builder.build()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_app_and_the_computer_are_shown() {
        for good in ["http://tauri.localhost/", "http://computer.localhost/ui/#chat", "about:blank"] {
            assert!(allowed(&Url::parse(good).unwrap()), "{good}");
        }
        for bad in ["https://example.com/", "http://computer.localhost:8080/", "http://user@computer.localhost/", "file:///sdcard/x",
                    "http://computer.localhost.example.com/"] {
            assert!(!allowed(&Url::parse(bad).unwrap()), "{bad}");
        }
    }

    #[test]
    fn the_scheme_only_reads_pages() {
        assert!(served("GET", "/ui/"));
        assert!(served("GET", "/ui/poolhouse-ui/poolhouse-ui.js"));
        assert!(!served("POST", "/ui/chat"));
        assert!(!served("GET", "/phone/v1/unlink"));
        assert!(!served("GET", "/ui/../phone/v1/me"));
    }

    #[test]
    fn a_problem_is_shown_as_text() {
        assert!(problem_page("<script>").contains("&lt;script&gt;"));
    }
}
