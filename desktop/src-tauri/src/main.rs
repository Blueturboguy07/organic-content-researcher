#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
//! Content Researcher. The window asks, this file checks the gate, and organic-core decides what may be shown.
mod gate;
mod net;
#[allow(dead_code)]
mod publik;

use gate::{PageGate, Shown};
use organic_core::{
    compose_business_context, extract_social_context, extract_website_context, ideas_prompt,
    link_allowed, looks_like_empty_spa, may_use_publik, normalize_handle, normalize_website,
    parse_ideas, replaces, BusinessProfile, Feed, Gate, May, DAY,
};
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::{Mutex, RwLock};
use tauri::{AppHandle, Emitter, Manager, State};
use tauri_plugin_opener::OpenerExt;

type Answer = Result<Value, String>;

#[derive(Default)]
struct App {
    gate: Gate,
    feed: RwLock<Option<Feed>>,
    /// The last 402 body, for the plan page. Its ticket lasts 30 minutes, so it stays in memory only.
    unpaid: Mutex<Option<Value>>,
    /// Held during an AI call, so two fast presses cannot pay twice.
    asking: Mutex<()>,
    /// Held while the plan window is open, so two fast presses cannot open overlapping plan flows.
    planning: Mutex<()>,
    loading: Mutex<()>,
}

fn now() -> i64 { std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs() as i64) }

fn folder(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app.path().app_data_dir().map_err(|e| e.to_string())?;
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    Ok(dir)
}

fn open_outside(app: &AppHandle, url: &str) { if link_allowed(url) { let _ = app.opener().open_url(url, None::<&str>); } }

// ---------- the research file ----------

fn load_saved(app: &AppHandle) {
    let saved = folder(app).ok().and_then(|d| std::fs::read(d.join("feed.zip")).ok()).and_then(|b| Feed::open(&b).ok());
    if let Some(feed) = saved { *app.state::<App>().feed.write().unwrap() = Some(feed); }
}

/// Get the newest file. A bad or older one changes nothing.
fn update_feed(app: &AppHandle) -> Result<bool, String> {
    let state = app.state::<App>();
    let _one = state.loading.lock().unwrap();
    let dir = folder(app)?;
    let bytes = net::download_feed(&dir.join("feed.download"))?;
    let feed = Feed::open(&bytes)?;
    let old = state.feed.read().unwrap().as_ref().map_or(0, Feed::made_at);
    if !replaces(old, feed.made_at(), now()) { return Ok(false); }
    std::fs::write(dir.join("feed.new"), &bytes).and_then(|_| std::fs::rename(dir.join("feed.new"), dir.join("feed.zip"))).map_err(|e| e.to_string())?;
    *state.feed.write().unwrap() = Some(feed);
    Ok(true)
}

fn with_feed<T>(app: &App, f: impl FnOnce(&Feed) -> T) -> Result<T, String> {
    app.gate.check()?;
    app.feed.read().unwrap().as_ref().map(f).ok_or_else(|| "The research is not on this computer yet.".into())
}

#[tauri::command]
fn status(app: State<App>) -> Answer {
    with_feed(&app, |f| json!({ "made_at": f.made_at(), "old": now() - f.made_at() > 3 * DAY, "footage": f.footage_types() }))
}
#[tauri::command]
fn formats(app: State<App>, platform: Option<String>) -> Answer { with_feed(&app, |f| json!(f.formats(now(), 21, platform.as_deref()))) }
#[tauri::command]
fn edits(app: State<App>, footage: String) -> Answer { with_feed(&app, |f| json!(f.edits(now(), &footage))) }
#[tauri::command]
fn videos(app: State<App>, days: u32, platform: Option<String>, topic: Option<String>) -> Answer {
    with_feed(&app, |f| json!(f.videos(now(), days, platform.as_deref(), topic.as_deref())))
}
#[tauri::command]
async fn refresh(app: AppHandle) -> Result<bool, String> {
    app.state::<App>().gate.check()?;
    tauri::async_runtime::spawn_blocking(move || update_feed(&app)).await.map_err(|e| e.to_string())?
}
#[tauri::command]
fn open_link(app: AppHandle, url: String) -> Result<(), String> {
    app.state::<App>().gate.check()?;
    if !link_allowed(&url) { return Err("This link does not lead to a video site.".into()); }
    open_outside(&app, &url);
    Ok(())
}

// ---------- the gate ----------

#[tauri::command]
fn gate_screen(app: State<App>, shown: State<Shown>) -> Value {
    json!({ "open": app.gate.check().is_ok(), "screen": shown.0.lock().unwrap().as_ref().map(|s| s.0.clone()) })
}
#[tauri::command]
fn gate_press(shown: State<Shown>, button: usize) {
    if let Some((_, tx)) = shown.0.lock().unwrap().take() { let _ = tx.send(button); }
}

fn start(app: AppHandle) {
    std::thread::spawn(move || {
        load_saved(&app);
        publik::ensure_signed_in(&mut PageGate { app: app.clone() });
        app.state::<App>().gate.open();
        let _ = app.emit_to("main", "ready", ());
        loop {
            let changed = update_feed(&app);
            let _ = app.emit_to("main", "feed", json!({ "changed": changed.as_ref().is_ok_and(|c| *c), "error": changed.err() }));
            std::thread::sleep(std::time::Duration::from_secs(6 * 3600));
        }
    });
}

// ---------- AI ----------

fn own_key_file(app: &AppHandle) -> Result<PathBuf, String> { Ok(folder(app)?.join("own-key.json")) }
fn own_key(app: &AppHandle) -> Option<Value> { serde_json::from_str(&std::fs::read_to_string(own_key_file(app).ok()?).ok()?).ok() }

/// What the settings show. The key itself never goes to the page.
#[tauri::command]
fn ai_settings(app: AppHandle) -> Answer {
    app.state::<App>().gate.check()?;
    let own = own_key(&app);
    let choice = publik::read_credential().and_then(|c| c["choice"].as_str().map(String::from));
    Ok(json!({ "choice": choice, "base_url": own.as_ref().map(|o| o["base_url"].clone()), "model": own.as_ref().map(|o| o["model"].clone()), "has_key": own.is_some() }))
}

#[tauri::command]
fn use_publik(app: AppHandle) -> Result<(), String> {
    app.state::<App>().gate.check()?;
    publik::set_choice(Some("publik"));
    Ok(())
}

#[tauri::command]
fn use_own_key(app: AppHandle, base_url: String, model: String, key: String) -> Result<(), String> {
    app.state::<App>().gate.check()?;
    let (base_url, model) = (base_url.trim(), model.trim());
    let old = own_key(&app).filter(|o| o["base_url"] == base_url); // a saved key never goes to another address
    let key = match key.trim() { "" => old.and_then(|o| o["key"].as_str().map(String::from)).unwrap_or_default(), k => k.to_string() };
    let local = ["http://localhost:", "http://127.0.0.1:"].iter().any(|p| base_url.starts_with(p));
    if !(base_url.starts_with("https://") || local) || base_url.contains(char::is_whitespace) { return Err("The address must start with https://".into()); }
    if model.is_empty() || key.is_empty() { return Err("Fill in the model and the key.".into()); }
    let path = own_key_file(&app)?;
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    { use std::os::unix::fs::OpenOptionsExt; options.mode(0o600); }
    let file = options.open(path).map_err(|e| e.to_string())?;
    serde_json::to_writer(file, &json!({ "base_url": base_url, "model": model, "key": key })).map_err(|e| e.to_string())?;
    publik::set_choice(Some("own_key"));
    Ok(())
}

// ---------- business context ----------

fn business_file(app: &AppHandle) -> Result<PathBuf, String> { Ok(folder(app)?.join("business.json")) }
fn load_business(app: &AppHandle) -> BusinessProfile {
    business_file(app).ok()
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}
fn save_business(app: &AppHandle, profile: &BusinessProfile) -> Result<(), String> {
    let path = business_file(app)?;
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    { use std::os::unix::fs::OpenOptionsExt; options.mode(0o600); }
    let file = options.open(path).map_err(|e| e.to_string())?;
    serde_json::to_writer(file, profile).map_err(|e| e.to_string())
}

#[tauri::command]
fn get_business(app: AppHandle) -> Answer {
    app.state::<App>().gate.check()?;
    Ok(json!(load_business(&app)))
}

#[tauri::command]
fn clear_business(app: AppHandle) -> Result<(), String> {
    app.state::<App>().gate.check()?;
    if let Ok(path) = business_file(&app) { let _ = std::fs::remove_file(path); }
    Ok(())
}

#[tauri::command]
async fn pull_business(app: AppHandle, website: String, instagram: String, tiktok: String, youtube: String) -> Answer {
    app.state::<App>().gate.check()?;
    tauri::async_runtime::spawn_blocking(move || do_pull_business(&app, &website, &instagram, &tiktok, &youtube))
        .await.map_err(|e| e.to_string())?
}

fn do_pull_business(app: &AppHandle, website: &str, instagram: &str, tiktok: &str, youtube: &str) -> Answer {
    let site_url = normalize_website(website)?;
    let user_ig = normalize_handle("instagram", instagram)?;
    let user_tt = normalize_handle("tiktok", tiktok)?;
    let user_yt = normalize_handle("youtube", youtube)?;
    if site_url.is_none() && user_ig.is_none() && user_tt.is_none() && user_yt.is_none() {
        return Err("Enter your website or at least one social handle.".into());
    }

    let mut fetch_ig = user_ig.clone();
    let mut fetch_tt = user_tt.clone();
    let mut fetch_yt = user_yt.clone();

    let mut warnings: Vec<String> = Vec::new();
    let site = if let Some(ref url) = site_url {
        match net::fetch_page(url, None) {
            Ok(html) => {
                let mut ctx = extract_website_context(url, &html);
                if looks_like_empty_spa(&ctx, &html) {
                    if let Some(rendered) = net::fetch_page_rendered(url) {
                        let rctx = extract_website_context(url, &rendered);
                        if rctx.excerpt.len() > ctx.excerpt.len() || !rctx.headings.is_empty() || !rctx.description.is_empty() {
                            ctx = rctx;
                        }
                    }
                }
                if fetch_ig.is_none() { fetch_ig = ctx.discovered.instagram.clone(); }
                if fetch_tt.is_none() { fetch_tt = ctx.discovered.tiktok.clone(); }
                if fetch_yt.is_none() { fetch_yt = ctx.discovered.youtube.clone(); }
                Some(ctx)
            }
            Err(e) => { warnings.push(format!("Website: {e}")); None }
        }
    } else {
        None
    };

    let targets: Vec<(&'static str, String)> = [
        fetch_ig.as_ref().map(|h| ("instagram", h.clone())),
        fetch_tt.as_ref().map(|h| ("tiktok", h.clone())),
        fetch_yt.as_ref().map(|h| ("youtube", h.clone())),
    ].into_iter().flatten().collect();

    let mut socials = Vec::new();
    std::thread::scope(|scope| {
        let handles: Vec<_> = targets.iter().map(|(plat, h)| {
            scope.spawn(move || {
                match net::fetch_social(plat, h) {
                    Ok((html, _)) => {
                        let mut sc = extract_social_context(plat, h, &html, None);
                        if *plat == "youtube" {
                            if let Some(ref cid) = sc.channel_id {
                                if let Some(xml) = net::fetch_youtube_rss(cid) {
                                    sc = extract_social_context(plat, h, &html, Some(&xml));
                                }
                            }
                        }
                        Ok(sc)
                    }
                    Err(e) => Err(format!("{plat} (@{h}): {e}")),
                }
            })
        }).collect();
        for h in handles {
            match h.join() {
                Ok(Ok(sc)) => socials.push(sc),
                Ok(Err(w)) => warnings.push(w),
                Err(_) => warnings.push("A social lookup did not finish.".into()),
            }
        }
    });

    // Do not wipe a previously saved business profile when every requested source failed (e.g. offline refresh).
    if site.is_none() && socials.is_empty() {
        let msg = if warnings.is_empty() {
            "Could not pull any public details from those sources.".into()
        } else {
            warnings.join(" · ")
        };
        return Err(msg);
    }

    let profile = BusinessProfile {
        website: site_url,
        instagram: user_ig,
        tiktok: user_tt,
        youtube: user_yt,
        site,
        socials,
        updated_at: now(),
    };
    save_business(app, &profile)?;
    Ok(json!({ "profile": profile, "warnings": warnings }))
}

/// {ideas} or {need, message, why, features}. `need` is "plan", "own_key" or "fellowship": the page offers the way on.
#[tauri::command]
async fn ideas(app: AppHandle, brief: String) -> Answer {
    tauri::async_runtime::spawn_blocking(move || make_ideas(&app, &brief)).await.map_err(|e| e.to_string())?
}

fn make_ideas(app: &AppHandle, brief: &str) -> Answer {
    let state = app.state::<App>();
    let profile = load_business(app);
    let brief = compose_business_context(&profile, brief)?;
    let formats = with_feed(&state, |f| f.formats(now(), 21, None))?;
    if formats.is_empty() { return Err("The research is too old to use. Get the newest one first.".into()); }
    let Ok(_one) = state.asking.try_lock() else { return Err("Your ideas are being written.".into()) };
    let own = own_key(app);
    let mine = own.as_ref().map(|o| (o["base_url"].as_str().unwrap_or_default().to_string(), o["key"].as_str().unwrap_or_default().to_string()));
    let (base_url, key, model) = match publik::resolve_provider(mine) {
        publik::Provider::NeedsOwnKey => return Ok(json!({ "need": "own_key", "message": "Add your own key first." })),
        publik::Provider::Own { base_url, api_key } => (base_url, api_key, own.and_then(|o| o["model"].as_str().map(String::from)).unwrap_or_default()),
        publik::Provider::Publik { base_url, api_key } => {
            let (code, wallet, message) = publik::read_wallet(&api_key)?;
            let Some(wallet) = wallet else { return Err(message.unwrap_or_else(|| format!("publik answered {code}. Try again."))) };
            match may_use_publik(&wallet) {
                May::Yes => {}
                May::Fellowship => return Ok(json!({ "need": "fellowship", "message": "Fellowship and promo credit does not cover this app. Use your own key." })),
                May::Unknown => return Err("publik did not say which credit you have. Try again in a minute.".into()),
            }
            (base_url, api_key, publik::MODELS[0].to_string())
        }
    };
    let (code, body) = net::chat(&base_url, &key, &model, &ideas_prompt(&brief, &formats))?;
    let e = &body["error"];
    match code {
        200 => {
            let found = parse_ideas(body["choices"][0]["message"]["content"].as_str().unwrap_or(""), &formats)?;
            let cards: Vec<Value> = found.iter().map(|i| {
                let mut card = json!(i);
                card["format"] = formats.iter().find(|f| f["format_id"] == i.format_id.as_str()).cloned().unwrap_or(Value::Null);
                card
            }).collect();
            Ok(json!({ "ideas": cards }))
        }
        402 => {
            let answer = json!({ "need": "plan", "message": e["message"].as_str().unwrap_or("Your AI credit is used up."), "why": e["why"], "features": e["features"] });
            *state.unpaid.lock().unwrap() = Some(body);
            Ok(answer)
        }
        _ => Err(e["message"].as_str().map(String::from).unwrap_or_else(|| format!("The AI answered {code}. Try again."))),
    }
}

/// Get a plan, inside the app: publik's own screen, then its plan page in the sign-in window.
#[tauri::command]
async fn get_plan(app: AppHandle) -> Answer {
    app.state::<App>().gate.check()?;
    tauri::async_runtime::spawn_blocking(move || {
        let state = app.state::<App>();
        let Ok(_one) = state.planning.try_lock() else { return Err("The plan page is already open.".into()) };
        let body = state.unpaid.lock().unwrap().take();
        let (choice, _) = publik::offer_plan(&mut PageGate { app: app.clone() }, body.as_ref());
        Ok(json!({ "choice": choice }))
    }).await.map_err(|e| e.to_string())?
}

fn main() {
    // The self-test has no window, so it also works on a computer with no screen.
    if std::env::var_os("PUBLIK_SELF_TEST").is_some() { println!("{}", publik::self_test()); return; }
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .manage(App::default())
        .manage(Shown::default())
        .register_uri_scheme_protocol("thumb", |ctx, request| {
            let name = request.uri().path().trim_start_matches('/').replace("%2F", "/").replace("%2f", "/");
            let bytes = with_feed(&ctx.app_handle().state::<App>(), |f| f.thumb(&name).map(<[u8]>::to_vec)).ok().flatten();
            let (code, cache) = if bytes.is_some() { (200, "public, max-age=86400, immutable") } else { (404, "no-store") };
            tauri::http::Response::builder()
                .status(code)
                .header("content-type", "image/jpeg")
                .header("cache-control", cache)
                .body(bytes.unwrap_or_default())
                .unwrap()
        })
        .invoke_handler(tauri::generate_handler![status, formats, edits, videos, refresh, open_link, gate_screen, gate_press, ai_settings, use_publik, use_own_key, get_business, pull_business, clear_business, ideas, get_plan])
        .setup(|app| { start(app.handle().clone()); Ok(()) })
        .run(tauri::generate_context!())
        .expect("the app could not start");
}
