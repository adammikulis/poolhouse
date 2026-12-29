//! The phone's part of the app: the commands of the phone's own page, answered by the Kotlin half (`app/android/phone`), and the
//! script that sends that page's `fetch()` calls under `/ui/` to the daemon on this phone (`shim.js`).

use tauri::plugin::{Builder, TauriPlugin};
use tauri::{Runtime, Url};

/// Whether the webview may show `url`: the app's own page. Anything else (a link a model wrote) stays where it is.
pub fn allowed(url: &Url) -> bool {
    matches!(url.scheme(), "http" | "https")
        && url.host_str() == Some("tauri.localhost")
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        || url.scheme() == "about" && url.path() == "blank"
        || url.scheme() == "blob"
}

pub fn init<R: Runtime>() -> TauriPlugin<R> {
    let builder = Builder::new("poolhouse-phone")
        .js_init_script(include_str!("shim.js"))
        .on_navigation(|_, url| allowed(url));
    #[cfg(target_os = "android")]
    let builder = builder.setup(|_app, api| {
        api.register_android_plugin("app.poolhouse.phone.bridge", "PhonePlugin")?;
        Ok(())
    });
    builder.build()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_app_is_shown() {
        for good in ["http://tauri.localhost/", "about:blank"] {
            assert!(allowed(&Url::parse(good).unwrap()), "{good}");
        }
        for bad in ["https://example.com/", "http://computer.localhost/", "http://tauri.localhost:8080/", "http://user@tauri.localhost/",
                    "file:///sdcard/x"] {
            assert!(!allowed(&Url::parse(bad).unwrap()), "{bad}");
        }
    }
}
