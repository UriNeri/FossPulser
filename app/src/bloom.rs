use crate::watch::{Watch, Zone};
use rune::{Image, ImageCache, TextEdit};
use serde::{Deserialize, Serialize};
use std::io::{Read, Write};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::thread;
use std::time::Instant;

#[derive(Clone, Copy, PartialEq)]
pub enum Tab {
    Detection,
    Motion,
    Zones,
}

#[derive(Serialize)]
struct Request<'a> {
    bundle: &'a Path,
    date: &'a str,
    threshold: f64,
    edge_floor: Option<f64>,
    enhancement: f64,
    cell_km: f64,
    horizon: u8,
    zones: &'a [Zone],
}

#[derive(Deserialize)]
pub struct Sample {
    pub from_date: String,
    pub to_date: String,
}

#[derive(Deserialize)]
pub struct Motion {
    pub status: String,
    pub reason: String,
    pub speed_km_day: Option<f64>,
    pub bearing_deg: Option<f64>,
    pub spread_km: Option<f64>,
    pub correlation: Option<f64>,
    pub map_dx: Option<f32>,
    pub map_dy: Option<f32>,
    pub samples: Vec<Sample>,
}

#[derive(Deserialize)]
pub struct Patch {
    pub id: usize,
    pub area_km2: f64,
    pub mean: f64,
    pub max: f64,
    pub x: f32,
    pub y: f32,
    pub motion: Motion,
    pub projection_path: Option<String>,
    pub possible_projection_path: Option<String>,
    pub clipped_cells: usize,
}

#[derive(Deserialize)]
pub struct Cell {
    pub patch_id: usize,
    pub x: f32,
    pub y: f32,
    pub width: f32,
    pub height: f32,
    pub mean: f64,
    pub max: f64,
    pub motion: Motion,
}

#[derive(Deserialize)]
pub struct Alert {
    pub zone_id: usize,
    pub name: String,
    pub threshold: f64,
    pub horizon: u8,
    pub status: String,
    pub reason: String,
    pub arrival_day: Option<u8>,
    pub arrival_date: Option<String>,
}

#[derive(Deserialize)]
pub struct Analysis {
    pub date: String,
    pub projection_date: String,
    pub threshold: f64,
    pub source: String,
    pub window_dates: Vec<String>,
    pub min_pixels: usize,
    pub coverage: f64,
    pub observed_path: String,
    pub patches: Vec<Patch>,
    pub horizon: u8,
    pub edge_floor: Option<f64>,
    pub enhancement: f64,
    pub cell_km: f64,
    pub cells: Vec<Cell>,
    pub alerts: Vec<Alert>,
    pub grid_path: String,
}

struct Job {
    child: Child,
    output: Receiver<Result<(Vec<u8>, String), String>>,
}

impl Drop for Job {
    fn drop(&mut self) {
        match self.child.try_wait() {
            Ok(Some(_)) => {}
            Ok(None) => {
                if let Err(error) = self.child.kill() {
                    eprintln!("Could not stop bloom worker: {error}");
                }
            }
            Err(error) => eprintln!("Could not query bloom worker: {error}"),
        }
        if let Err(error) = self.child.wait() {
            eprintln!("Could not reap bloom worker: {error}");
        }
    }
}

impl Job {
    fn start(worker: &Path, request: &Request<'_>) -> Result<Self, String> {
        let payload = serde_json::to_vec(request).map_err(|error| error.to_string())?;
        let child = Command::new(worker)
            .args(["-m", "pipeline.bloom"])
            .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join(".."))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|error| format!("Could not start bloom worker: {error}"))?;
        let (sender, output) = mpsc::channel();
        let mut job = Self { child, output };
        let mut stdin = job.child.stdin.take().ok_or("Worker stdin unavailable")?;
        let mut stdout = job.child.stdout.take().ok_or("Worker stdout unavailable")?;
        let mut stderr = job.child.stderr.take().ok_or("Worker stderr unavailable")?;
        thread::spawn(move || {
            let errors = thread::spawn(move || {
                let mut bytes = String::new();
                stderr.read_to_string(&mut bytes).map(|_| bytes)
            });
            let mut bytes = Vec::new();
            let result = stdout
                .read_to_end(&mut bytes)
                .map_err(|error| error.to_string())
                .and_then(|_| {
                    errors
                        .join()
                        .map_err(|_| "Bloom stderr reader stopped unexpectedly".to_owned())?
                        .map(|errors| (bytes, errors))
                        .map_err(|error| error.to_string())
                });
            let _ = sender.send(result);
        });
        stdin
            .write_all(&payload)
            .map_err(|error| format!("Could not send bloom request: {error}"))?;
        Ok(job)
    }

    fn poll(&mut self) -> Option<Result<Analysis, String>> {
        let status = match self.child.try_wait() {
            Ok(Some(status)) => status,
            Ok(None) => return None,
            Err(error) => return Some(Err(format!("Bloom worker status failed: {error}"))),
        };
        let result = match self.output.try_recv() {
            Ok(result) => result,
            Err(TryRecvError::Empty) => return None,
            Err(TryRecvError::Disconnected) => {
                return Some(Err("Bloom worker output channel closed unexpectedly".into()));
            }
        };
        Some(result.and_then(|(bytes, errors)| {
            if !status.success() {
                return Err(format!(
                    "Bloom worker exited with {status}: {}",
                    errors.trim()
                ));
            }
            if !errors.trim().is_empty() {
                eprintln!("Bloom worker: {}", errors.trim());
            }
            serde_json::from_slice(&bytes)
                .map_err(|error| format!("Invalid bloom worker result: {error}"))
        }))
    }
}

pub struct Bloom {
    pub tab: Tab,
    pub threshold: TextEdit,
    pub adaptive: bool,
    pub edge_floor: TextEdit,
    pub enhancement: TextEdit,
    pub cell_km: TextEdit,
    pub horizon: TextEdit,
    pub show_vectors: bool,
    pub show_ambiguous: bool,
    pub show_speed: bool,
    pub focused_cell: Option<usize>,
    pub hovered_cell: Option<usize>,
    pub watch: Watch,
    pub auto_pending: Option<Instant>,
    pub message: String,
    pub analysis: Option<Analysis>,
    pub selected: usize,
    pub show_observed: bool,
    pub show_projection: bool,
    pub observed: Option<Image>,
    pub projection: Option<Image>,
    pub possible_projection: Option<Image>,
    pub grid: Option<Image>,
    job: Option<Job>,
}

impl Default for Bloom {
    fn default() -> Self {
        Self {
            tab: Tab::Detection,
            threshold: TextEdit::new("0.5"),
            adaptive: true,
            edge_floor: TextEdit::new("0.02"),
            enhancement: TextEdit::new("10"),
            cell_km: TextEdit::new("8"),
            horizon: TextEdit::new("1"),
            show_vectors: true,
            show_ambiguous: false,
            show_speed: false,
            focused_cell: None,
            hovered_cell: None,
            watch: Watch::default(),
            auto_pending: None,
            message: "Identify elevated-chlorophyll patches in the displayed day's primary data."
                .into(),
            analysis: None,
            selected: 0,
            show_observed: true,
            show_projection: false,
            observed: None,
            projection: None,
            possible_projection: None,
            grid: None,
            job: None,
        }
    }
}

impl Bloom {
    pub fn running(&self) -> bool {
        self.job.is_some()
    }

    pub fn clear(&mut self, message: &str) {
        self.job = None;
        self.analysis = None;
        self.observed = None;
        self.projection = None;
        self.possible_projection = None;
        self.grid = None;
        self.focused_cell = None;
        self.hovered_cell = None;
        self.auto_pending = None;
        self.watch.drawing = false;
        self.watch.draft.clear();
        self.show_projection = false;
        self.selected = 0;
        self.message = message.into();
    }

    pub fn start(&mut self, worker: &Path, bundle: &Path, date: &str) {
        self.clear("Analyzing trailing observations...");
        let threshold = match self.threshold.text.trim().parse::<f64>() {
            Ok(value) if value.is_finite() && value > 0.0 => value,
            _ => {
                self.message = "Enter a finite chlorophyll threshold greater than zero.".into();
                return;
            }
        };
        let parse = |edit: &TextEdit, name: &str| {
            edit.text
                .trim()
                .parse::<f64>()
                .ok()
                .filter(|v| v.is_finite())
                .ok_or_else(|| format!("Enter a finite numeric {name}."))
        };
        let settings = (|| {
            let floor = if self.adaptive {
                let value = parse(&self.edge_floor, "tail floor")?;
                if value <= 0.0 || value > threshold {
                    return Err(
                        "Tail floor must be positive and no greater than the seed threshold."
                            .into(),
                    );
                }
                Some(value)
            } else {
                None
            };
            let enhancement = parse(&self.enhancement, "local enhancement percentage")? / 100.0;
            let cell_km = parse(&self.cell_km, "cell size in km")?;
            let horizon = self
                .horizon
                .text
                .trim()
                .parse::<u8>()
                .map_err(|_| "Projection horizon must be 1, 2, or 3 days.")?;
            if !(0.0..=2.0).contains(&enhancement)
                || !(4.0..=30.0).contains(&cell_km)
                || !(1..=3).contains(&horizon)
            {
                return Err(
                    "Use enhancement 0-200%, cells 4-30 km and projection 1-3 days.".into(),
                );
            }
            Ok((floor, enhancement, cell_km, horizon))
        })();
        let (edge_floor, enhancement, cell_km, horizon) = match settings {
            Ok(values) => values,
            Err(error) => {
                self.message = error;
                return;
            }
        };
        match Job::start(
            worker,
            &Request {
                bundle,
                date,
                threshold,
                edge_floor,
                enhancement,
                cell_km,
                horizon,
                zones: &self.watch.zones,
            },
        ) {
            Ok(job) => self.job = Some(job),
            Err(error) => self.message = error,
        }
    }

    pub fn select(&mut self, index: usize, cache: Option<&ImageCache>, width: f32) {
        self.selected = index;
        self.projection = self
            .analysis
            .as_ref()
            .and_then(|a| a.patches.get(index))
            .and_then(|p| p.projection_path.as_ref())
            .and_then(|path| cache.map(|cache| cache.file(path, width, 1.0)));
        self.possible_projection = self
            .analysis
            .as_ref()
            .and_then(|a| a.patches.get(index))
            .and_then(|p| p.possible_projection_path.as_ref())
            .and_then(|path| cache.map(|cache| cache.file(path, width, 1.0)));
    }

    pub fn poll(&mut self, cache: Option<&ImageCache>, width: f32) -> bool {
        let Some(result) = self.job.as_mut().and_then(Job::poll) else {
            return false;
        };
        self.job = None;
        match result {
            Ok(analysis) => {
                self.message = format!("{} potential patches identified.", analysis.patches.len());
                self.observed = cache.map(|cache| cache.file(&analysis.observed_path, width, 1.0));
                self.grid = cache.map(|cache| cache.file(&analysis.grid_path, width, 1.0));
                self.analysis = Some(analysis);
                self.select(0, cache, width);
            }
            Err(error) => self.message = error,
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_threshold_is_reported_without_starting_worker() {
        let mut bloom = Bloom::default();
        for value in ["NaN", "inf", "0", "-1", ""] {
            bloom.threshold.replace_text(value);
            bloom.start(
                Path::new("/not-a-worker"),
                Path::new("/bundle"),
                "2026-01-01",
            );
            assert!(!bloom.running());
            assert!(bloom.message.contains("greater than zero"));
        }
    }

    #[test]
    fn invalidation_removes_all_stale_layers() {
        let mut bloom = Bloom::default();
        bloom.analysis = Some(Analysis {
            date: "2026-01-01".into(),
            projection_date: "2026-01-02".into(),
            threshold: 0.5,
            source: "synthetic".into(),
            window_dates: vec!["2026-01-01".into()],
            min_pixels: 9,
            coverage: 1.0,
            observed_path: "/synthetic.png".into(),
            patches: Vec::new(),
            horizon: 1,
            edge_floor: None,
            enhancement: 0.1,
            cell_km: 8.0,
            cells: Vec::new(),
            alerts: Vec::new(),
            grid_path: "/cells.png".into(),
        });
        bloom.show_projection = true;
        bloom.selected = 3;
        bloom.focused_cell = Some(2);
        bloom.hovered_cell = Some(1);
        bloom.auto_pending = Some(Instant::now());
        bloom.clear("Date changed");
        assert!(bloom.analysis.is_none());
        assert!(bloom.observed.is_none());
        assert!(bloom.projection.is_none());
        assert!(bloom.possible_projection.is_none());
        assert!(bloom.grid.is_none());
        assert!(bloom.focused_cell.is_none());
        assert!(bloom.hovered_cell.is_none());
        assert!(bloom.auto_pending.is_none());
        assert!(!bloom.show_projection);
        assert_eq!(bloom.selected, 0);
    }
}
