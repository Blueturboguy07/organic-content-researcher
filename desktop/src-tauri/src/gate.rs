//! Sign in with publik, drawn in the app's own page. The sign-in itself opens in a child window, never in a browser.
use crate::publik::{GateUi, Screen};
use serde_json::{json, Value};
use std::sync::{atomic::AtomicBool, mpsc, Arc, Mutex};
use tauri::webview::{NewWindowResponse, PageLoadEvent};
use tauri::{AppHandle, Emitter, Manager, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent};

/// The screen that is up now and the way back for its button. The page asks for it when it loads, so no event is lost.
#[derive(Default)]
pub struct Shown(pub Mutex<Option<(Value, mpsc::Sender<usize>)>>);

pub struct PageGate { pub app: AppHandle }

impl GateUi for PageGate {
    fn show(&mut self, s: &Screen, _done: Arc<AtomicBool>) -> Option<&'static str> {
        let (tx, rx) = mpsc::channel();
        let labels: Vec<&str> = s.buttons.iter().map(|b| b.1).collect();
        let screen = json!({ "id": s.id, "title": s.title, "body": s.body, "note": s.note, "buttons": labels });
        *self.app.state::<Shown>().0.lock().unwrap() = Some((screen.clone(), tx));
        let _ = self.app.emit_to("main", "gate", screen);
        let pressed = rx.recv().ok();
        let _ = self.app.emit_to("main", "gate", Value::Null);
        s.buttons.get(pressed?).map(|b| b.0)
    }
    fn open_url(&mut self, url: &str) { crate::open_outside(&self.app, url); }
    fn sign_in(&mut self) -> Option<Box<dyn FnOnce(&str) -> &'static str + '_>> {
        let app = self.app.clone();
        Some(Box::new(move |url: &str| sign_in_window(&app, url)))
    }
}

/// From publik's page for Tauri. Blocks until the sign-in ends, so it never runs on the main thread.
fn sign_in_window(app: &AppHandle, embed_url: &str) -> &'static str {
    if let Some(old) = app.get_webview_window("publik-sign-in") { let _ = old.destroy(); }
    let (Some(main), Ok(url)) = (app.get_webview_window("main"), embed_url.parse::<Url>()) else { return "closed" };
    let (tx, rx) = mpsc::channel();
    let done = tx.clone();
    let window = WebviewWindowBuilder::new(app, "publik-sign-in", WebviewUrl::External(url))
        .title("Sign in with publik")
        .inner_size(480.0, 720.0)
        .incognito(true)
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .on_navigation(|url| matches!(url.scheme(), "https" | "http" | "about" | "blob" | "data"))
        .on_page_load(move |window, page| {
            if matches!(page.event(), PageLoadEvent::Finished) && page.url().path().starts_with("/embed/done") {
                let _ = done.send("done");
                let _ = window.close();
            }
        })
        .parent(&main)
        .and_then(|builder| builder.build());
    let Ok(window) = window else { return "closed" };
    window.on_window_event(move |event| if let WindowEvent::Destroyed = event { let _ = tx.send("closed"); });
    rx.recv().unwrap_or("closed")
}
