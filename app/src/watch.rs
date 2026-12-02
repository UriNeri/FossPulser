use rune::TextEdit;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;

pub fn map_to_geo(point: [f32; 2], bbox: [f32; 4], size: [f32; 2]) -> [f64; 2] {
    [
        f64::from(bbox[0]) + f64::from(point[0] / size[0]) * f64::from(bbox[2] - bbox[0]),
        f64::from(bbox[3]) - f64::from(point[1] / size[1]) * f64::from(bbox[3] - bbox[1]),
    ]
}

pub fn geo_to_map(point: [f64; 2], bbox: [f32; 4], size: [f32; 2]) -> [f32; 2] {
    [
        ((point[0] - f64::from(bbox[0])) / f64::from(bbox[2] - bbox[0])) as f32 * size[0],
        ((f64::from(bbox[3]) - point[1]) / f64::from(bbox[3] - bbox[1])) as f32 * size[1],
    ]
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Zone {
    pub id: usize,
    pub name: String,
    pub polygon: Vec<[f64; 2]>,
    pub threshold: f64,
    pub horizon: u8,
}

impl Zone {
    fn validate(&self) -> Result<(), String> {
        if self.id == 0 || self.name.trim().is_empty() {
            return Err("A watch zone needs a positive ID and a name.".into());
        }
        if !self.threshold.is_finite() || self.threshold <= 0.0 || !(1..=3).contains(&self.horizon)
        {
            return Err("Use a positive intensity in mg/m^3 and a 1-3 day horizon.".into());
        }
        let p = &self.polygon;
        if !(3..=512).contains(&p.len())
            || p.iter().any(|v| {
                !v[0].is_finite() || !v[1].is_finite() || v[0].abs() > 180.0 || v[1].abs() > 90.0
            })
        {
            return Err("Draw a geographic polygon with 3-512 distinct points.".into());
        }
        let area: f64 = (0..p.len())
            .map(|i| {
                let next = p[(i + 1) % p.len()];
                p[i][0] * next[1] - next[0] * p[i][1]
            })
            .sum();
        if area.abs() < 1e-10 {
            return Err("The watch zone must enclose an area.".into());
        }
        for i in 0..p.len() {
            for j in i + 1..p.len() {
                if j == i + 1 || (i == 0 && j == p.len() - 1) {
                    continue;
                }
                if segments_intersect(p[i], p[(i + 1) % p.len()], p[j], p[(j + 1) % p.len()]) {
                    return Err("The zone boundary crosses itself. Draw a simple loop.".into());
                }
            }
        }
        Ok(())
    }
}

fn segments_intersect(a: [f64; 2], b: [f64; 2], c: [f64; 2], d: [f64; 2]) -> bool {
    let cross = |p: [f64; 2], q: [f64; 2], r: [f64; 2]| {
        (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    };
    if a[0].min(b[0]) > c[0].max(d[0])
        || c[0].min(d[0]) > a[0].max(b[0])
        || a[1].min(b[1]) > c[1].max(d[1])
        || c[1].min(d[1]) > a[1].max(b[1])
    {
        return false;
    }
    cross(a, b, c) * cross(a, b, d) <= 0.0 && cross(c, d, a) * cross(c, d, b) <= 0.0
}

#[derive(Deserialize, Serialize)]
struct Saved {
    version: u8,
    zones: Vec<Zone>,
}

pub struct Watch {
    pub zones: Vec<Zone>,
    pub selected: Option<usize>,
    pub drawing: bool,
    pub draft: Vec<[f64; 2]>,
    pub name: TextEdit,
    pub threshold: TextEdit,
    pub horizon: TextEdit,
    pub radius: TextEdit,
    pub message: String,
    path: Option<PathBuf>,
    load_failed: bool,
}

impl Default for Watch {
    fn default() -> Self {
        let directory = std::env::var_os("XDG_CONFIG_HOME")
            .filter(|p| !p.is_empty())
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").map(|p| PathBuf::from(p).join(".config")));
        Self::load(directory.map(|p| p.join("fosspulser/bloom-zones.json")))
    }
}

impl Watch {
    fn load(path: Option<PathBuf>) -> Self {
        let mut state = Self {
            zones: Vec::new(),
            selected: None,
            drawing: false,
            draft: Vec::new(),
            name: TextEdit::new("Watch zone"),
            threshold: TextEdit::new("1"),
            horizon: TextEdit::new("3"),
            radius: TextEdit::new("10"),
            message: "Saved geographic zones. No analysis means UNKNOWN, not safe.".into(),
            path,
            load_failed: false,
        };
        let result = state
            .path
            .as_ref()
            .ok_or_else(|| {
                "Cannot locate a persistent config directory (HOME/XDG_CONFIG_HOME).".to_owned()
            })
            .and_then(|path| match std::fs::read(path) {
                Ok(bytes) => {
                    let saved: Saved = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
                    if saved.version != 1 {
                        return Err("Unsupported watch-zone file version.".into());
                    }
                    for (i, zone) in saved.zones.iter().enumerate() {
                        zone.validate()?;
                        if saved.zones[..i].iter().any(|z| z.id == zone.id) {
                            return Err("Duplicate watch-zone IDs.".into());
                        }
                    }
                    Ok(saved.zones)
                }
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(Vec::new()),
                Err(error) => Err(error.to_string()),
            });
        match result {
            Ok(zones) => state.zones = zones,
            Err(error) => {
                state.load_failed = true;
                state.message = format!(
                    "Could not load watch zones: {error} Fix the config file before saving."
                );
            }
        }
        state
    }

    fn settings(&self) -> Result<(String, f64, u8), String> {
        let name = self.name.text.trim().to_owned();
        let threshold = self
            .threshold
            .text
            .trim()
            .parse::<f64>()
            .map_err(|_| "Enter a numeric watch intensity in mg/m^3.")?;
        let horizon = self
            .horizon
            .text
            .trim()
            .parse::<u8>()
            .map_err(|_| "Enter a watch horizon of 1, 2, or 3 days.")?;
        if name.is_empty()
            || !threshold.is_finite()
            || threshold <= 0.0
            || !(1..=3).contains(&horizon)
        {
            return Err("Enter a name, positive watch intensity and a 1-3 day horizon.".into());
        }
        Ok((name, threshold, horizon))
    }

    fn commit(&mut self, zones: Vec<Zone>) -> Result<(), String> {
        if self.load_failed {
            return Err(
                "Watch-zone config could not be loaded; it will not be overwritten.".into(),
            );
        }
        let path = self
            .path
            .as_ref()
            .ok_or("Persistent watch-zone path unavailable.")?;
        let parent = path.parent().ok_or("Invalid watch-zone config path.")?;
        let bytes = serde_json::to_vec_pretty(&Saved {
            version: 1,
            zones: zones.clone(),
        })
        .map_err(|e| e.to_string())?;
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        let temporary = path.with_extension(format!("{}.tmp", std::process::id()));
        std::fs::write(&temporary, bytes)
            .map_err(|e| format!("Could not save watch zones: {e}"))?;
        if let Err(error) = std::fs::rename(&temporary, path) {
            if let Err(cleanup) = std::fs::remove_file(&temporary) {
                eprintln!("Could not remove watch-zone temporary file: {cleanup}");
            }
            return Err(format!("Could not publish watch zones: {error}"));
        }
        self.zones = zones;
        Ok(())
    }

    pub fn begin(&mut self) {
        match self.settings() {
            Ok(_) => {
                self.drawing = true;
                self.draft.clear();
                self.message = "Drag a closed loop on the map, then release. Panning is disabled while drawing.".into();
            }
            Err(error) => self.message = error,
        }
    }

    pub fn finish(&mut self, cancelled: bool) -> bool {
        self.drawing = false;
        if cancelled {
            self.draft.clear();
            self.message = "Zone drawing cancelled.".into();
            return false;
        }
        let result = self.settings().and_then(|(name, threshold, horizon)| {
            let mut polygon = self.draft.clone();
            if polygon.len() > 1 && polygon.first() == polygon.last() {
                polygon.pop();
            }
            let id = self
                .zones
                .iter()
                .map(|z| z.id)
                .max()
                .unwrap_or(0)
                .checked_add(1)
                .ok_or("No more watch-zone IDs available.")?;
            let zone = Zone {
                id,
                name,
                threshold,
                horizon,
                polygon,
            };
            zone.validate()?;
            let mut zones = self.zones.clone();
            zones.push(zone);
            self.commit(zones)
        });
        match result {
            Ok(()) => {
                self.selected = Some(self.zones.len() - 1);
                self.draft.clear();
                self.message =
                    "Zone saved. See analysis status above for updated arrival scenarios.".into();
                true
            }
            Err(error) => {
                self.message = format!("Zone not saved: {error}");
                false
            }
        }
    }

    pub fn select(&mut self, index: usize) {
        if let Some(zone) = self.zones.get(index) {
            self.selected = Some(index);
            self.name.replace_text(&zone.name);
            self.threshold.replace_text(zone.threshold.to_string());
            self.horizon.replace_text(zone.horizon.to_string());
        } else {
            self.message = "Selected watch zone no longer exists.".into();
        }
    }

    pub fn apply(&mut self) -> bool {
        let result = self.settings().and_then(|(name, threshold, horizon)| {
            let index = self.selected.ok_or("Select a saved watch zone first.")?;
            let mut zones = self.zones.clone();
            let zone = zones
                .get_mut(index)
                .ok_or("Selected zone no longer exists.")?;
            zone.name = name;
            zone.threshold = threshold;
            zone.horizon = horizon;
            self.commit(zones)
        });
        match result {
            Ok(()) => {
                self.message = "Watch-zone settings saved.".into();
                true
            }
            Err(error) => {
                self.message = error;
                false
            }
        }
    }

    pub fn remove(&mut self, index: usize) -> bool {
        if index >= self.zones.len() {
            self.message = "Selected watch zone no longer exists.".into();
            return false;
        }
        let mut zones = self.zones.clone();
        zones.remove(index);
        match self.commit(zones) {
            Ok(()) => {
                self.selected = None;
                self.message = "Watch zone removed.".into();
                true
            }
            Err(error) => {
                self.message = error;
                false
            }
        }
    }

    pub fn add_circles(&mut self, plants: Vec<(String, [f64; 2])>) -> bool {
        let result = self.settings().and_then(|(_, threshold, horizon)| {
            let radius = self
                .radius
                .text
                .trim()
                .parse::<f64>()
                .map_err(|_| "Enter a numeric plant-zone radius in km.")?;
            if !radius.is_finite() || !(1.0..=50.0).contains(&radius) {
                return Err("Plant-zone radius must be 1-50 km.".into());
            }
            if plants.is_empty() {
                return Err(
                    "No Israeli desalination plant pins are present in this bundle.".into(),
                );
            }
            let mut zones = self.zones.clone();
            let mut id = zones.iter().map(|z| z.id).max().unwrap_or(0);
            for (name, [lon, lat]) in plants {
                if zones.iter().any(|z| z.name == name) {
                    continue;
                }
                id = id
                    .checked_add(1)
                    .ok_or("No more watch-zone IDs available.")?;
                let polygon = (0..48)
                    .map(|i| {
                        let angle = std::f64::consts::TAU * i as f64 / 48.0;
                        [
                            lon + radius * angle.cos() / (111.195 * lat.to_radians().cos()),
                            lat + radius * angle.sin() / 111.195,
                        ]
                    })
                    .collect();
                let zone = Zone {
                    id,
                    name,
                    polygon,
                    threshold,
                    horizon,
                };
                zone.validate()?;
                zones.push(zone);
            }
            self.commit(zones)
        });
        match result {
            Ok(()) => {
                self.message =
                    "Plant circles saved around facility pins, not verified intake locations."
                        .into();
                true
            }
            Err(error) => {
                self.message = error;
                false
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn square() -> Vec<[f64; 2]> {
        vec![[34.0, 32.0], [34.1, 32.0], [34.1, 32.1], [34.0, 32.1]]
    }

    #[test]
    fn drawn_zone_settings_persist_and_invalid_edits_do_not_overwrite() {
        let root = std::env::temp_dir().join(format!("fosspulser-watch-{}", std::process::id()));
        let path = root.join("zones.json");
        let mut watch = Watch::load(Some(path.clone()));
        watch.begin();
        watch.draft = square();
        assert!(watch.finish(false));
        let bytes = std::fs::read(&path).unwrap();
        let mut loaded = Watch::load(Some(path.clone()));
        assert_eq!(loaded.zones[0].polygon, square());
        loaded.select(0);
        loaded.horizon.replace_text("4");
        assert!(!loaded.apply());
        assert_eq!(std::fs::read(&path).unwrap(), bytes);
        loaded.horizon.replace_text("2");
        assert!(loaded.apply());
        assert_eq!(Watch::load(Some(path.clone())).zones[0].horizon, 2);
        assert!(loaded.remove(0));
        assert!(Watch::load(Some(path.clone())).zones.is_empty());
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(root).unwrap();
    }

    #[test]
    fn cancelled_and_crossing_polygons_are_not_saved() {
        let mut watch = Watch::load(None);
        watch.begin();
        watch.draft = square();
        assert!(!watch.finish(true));
        assert!(watch.zones.is_empty());
        let crossing = Zone {
            id: 1,
            name: "crossed".into(),
            threshold: 1.0,
            horizon: 3,
            polygon: vec![[0.0, 0.0], [2.0, 2.0], [0.0, 2.0], [2.0, 0.0]],
        };
        assert!(crossing.validate().is_err());
    }

    #[test]
    fn corrupt_config_is_reported_and_never_overwritten() {
        let path =
            std::env::temp_dir().join(format!("fosspulser-bad-zones-{}.json", std::process::id()));
        std::fs::write(&path, "broken JSON").unwrap();
        let mut watch = Watch::load(Some(path.clone()));
        assert!(watch.message.contains("Could not load"));
        watch.begin();
        watch.draft = square();
        assert!(!watch.finish(false));
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "broken JSON");
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn geographic_zones_round_trip_map_coordinates() {
        let bbox = [29.0, 29.3, 36.0, 33.4];
        let size = [1200.0, 702.0];
        for point in [[0.0, 0.0], [1200.0, 702.0], [940.0, 250.0]] {
            let round_trip = geo_to_map(map_to_geo(point, bbox, size), bbox, size);
            assert!((round_trip[0] - point[0]).abs() < 0.001);
            assert!((round_trip[1] - point[1]).abs() < 0.001);
        }
    }
}
