use crate::bloom::{Cell, Tab};
use crate::watch::{geo_to_map, map_to_geo};
use crate::{
    c, clamp_pan, reset_map, start_bloom, State, ACCENT, BTN_BG, PANEL_BG_SOLID, TEXT_MUTED,
    TEXT_PRIMARY,
};
use rune::tok::type_;
use rune::{
    canvas, col, el, row, text, text_input, Drag, El, Image, Phase, ScrollSpec, Shape, SurfaceFit,
    TextEdit, Tx,
};

fn note(value: impl Into<String>) -> El {
    text(value.into())
        .w_full()
        .wrap()
        .font(type_::LABEL)
        .color(c(TEXT_MUTED))
}

fn button(
    key: &str,
    label: impl Into<String>,
    active: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    el().key(key)
        .w_full()
        .padding(7.0)
        .radius(6.0)
        .fill(c(if active { "#244b48" } else { BTN_BG }))
        .on_press(action)
        .child(note(label))
}

fn input(
    edit: &TextEdit,
    key: &str,
    label: &str,
    access: fn(&mut State) -> &mut TextEdit,
    invalidate: bool,
) -> El {
    col().w_full().gap(3.0).child(note(label)).child(
        text_input(edit, type_::BODY)
            .key(key)
            .label(label)
            .single_line()
            .w_full()
            .h(30.0)
            .padding(6.0)
            .radius(6.0)
            .fill(c(BTN_BG))
            .on_edit(access)
            .on_input_change(move |s: &mut State, _tx: &mut Tx| {
                if invalidate {
                    s.bloom
                        .clear("Settings changed. Update analysis and warnings.");
                }
            }),
    )
}

pub fn panel(s: &State) -> El {
    let mut tabs = row().w_full().gap(3.0);
    for (tab, key, label) in [
        (Tab::Detection, "bloom-detection-tab", "Edges"),
        (Tab::Motion, "bloom-motion-tab", "Motion"),
        (Tab::Zones, "bloom-zones-tab", "Zones"),
    ] {
        tabs = tabs.child(
            el().key(key)
                .grow(1.0)
                .padding(6.0)
                .radius(6.0)
                .fill(c(if s.bloom.tab == tab {
                    "#244b48"
                } else {
                    BTN_BG
                }))
                .on_press(move |s: &mut State| s.bloom.tab = tab)
                .child(text(label).font(type_::LABEL).color(c(TEXT_PRIMARY))),
        );
    }
    let body = match s.bloom.tab {
        Tab::Detection => detection(s),
        Tab::Motion => motion_panel(s),
        Tab::Zones => zones_panel(s),
    };
    col()
        .w_full()
        .gap(8.0)
        .child(text("BLOOM EXPLORER").font(type_::LABEL).color(c(ACCENT)))
        .child(tabs)
        .child(button(
            "identify-bloom",
            if s.bloom.running() {
                "Cancel analysis"
            } else {
                "Update analysis / warnings"
            },
            false,
            |s| {
                if s.bloom.running() {
                    s.bloom.clear("Bloom analysis cancelled.");
                } else {
                    start_bloom(s);
                }
            },
        ))
        .child(note(&s.bloom.message))
        .child(body)
}

fn detection(s: &State) -> El {
    let mut panel = col()
        .w_full()
        .gap(8.0)
        .child(note(
            "Potential chlorophyll patterns, not species or toxicity detection.",
        ))
        .child(input(
            &s.bloom.threshold,
            "bloom-threshold",
            "Strong seed (mg/m^3)",
            |s| &mut s.bloom.threshold,
            true,
        ))
        .child(button(
            "bloom-adaptive",
            format!(
                "Adaptive tail edges: {}",
                if s.bloom.adaptive { "ON" } else { "OFF" }
            ),
            s.bloom.adaptive,
            |s| {
                s.bloom.adaptive = !s.bloom.adaptive;
                s.bloom.clear("Boundary method changed. Update analysis.");
            },
        ));
    if s.bloom.adaptive {
        panel = panel
            .child(input(&s.bloom.edge_floor, "bloom-edge-floor", "Faint-tail floor (mg/m^3)",
                         |s| &mut s.bloom.edge_floor, true))
            .child(input(&s.bloom.enhancement, "bloom-enhancement", "Local background enhancement (%)",
                         |s| &mut s.bloom.enhancement, true))
            .child(note("Grow only connected, locally enhanced tails above the floor. Lower enhancement includes weaker edges, but may include background."))
            .child(button("bloom-tail-preset", "Faint-tail preset (0.1 / 0.02 / 10%)", false, |s| {
                s.bloom.adaptive = true;
                s.bloom.threshold.replace_text("0.1");
                s.bloom.edge_floor.replace_text("0.02");
                s.bloom.enhancement.replace_text("10");
                s.bloom.clear("Faint-tail preset selected. Update analysis.");
            }));
    }
    let Some(a) = s.bloom.analysis.as_ref() else {
        return panel;
    };
    panel = panel
        .child(note(format!(
            "Observed: {} | seed {:.3} mg/m^3",
            a.date, a.threshold
        )))
        .child(note(match a.edge_floor {
            Some(floor) => format!(
                "Tail floor {floor:.3}, local enhancement {:.0}%.",
                a.enhancement * 100.0
            ),
            None => "Absolute threshold only.".into(),
        }))
        .child(button(
            "bloom-observed-toggle",
            format!(
                "Cyan boundaries: {}",
                if s.bloom.show_observed { "ON" } else { "OFF" }
            ),
            s.bloom.show_observed,
            |s| s.bloom.show_observed = !s.bloom.show_observed,
        ));
    if a.patches.is_empty() {
        return panel.child(note("No qualifying patches."));
    }
    let mut choices = col().w_full().h(120.0).gap(4.0).scroll(ScrollSpec {
        stick_bottom: false,
    });
    for (index, patch) in a.patches.iter().enumerate() {
        choices = choices.child(button(
            &format!("bloom-choice-{}", patch.id),
            format!("Patch {}: {:.1} km^2", patch.id, patch.area_km2),
            index == s.bloom.selected,
            move |s| {
                s.bloom
                    .select(index, s.cache.as_ref(), s.manifest.map_width);
            },
        ));
    }
    panel = panel.child(choices);
    if let Some(patch) = a.patches.get(s.bloom.selected) {
        panel = panel
            .child(note(format!(
                "Patch {}: mean {:.3}, max {:.3} mg/m^3",
                patch.id, patch.mean, patch.max
            )))
            .child(note(format!("Whole-patch match: {}", patch.motion.reason)))
            .child(note(
                "Local cells can resolve movement even when the whole patch does not. Open Motion.",
            ));
    }
    panel.child(note(format!("Native marine coverage {:.1}%; minimum {} source cells.",
                             a.coverage * 100.0, a.min_pixels)))
        .child(note(&a.source))
        .child(note("Finite provider values are not a cloud-free coverage estimate. Boundaries remain limited by source resolution."))
}

fn motion_panel(s: &State) -> El {
    let mut panel = col().w_full().gap(8.0)
        .child(input(&s.bloom.cell_km, "bloom-cell-km", "Motion cell size: 4-30 km",
                     |s| &mut s.bloom.cell_km, true))
        .child(input(&s.bloom.horizon, "bloom-horizon", "Projection horizon: 1-3 days",
                     |s| &mut s.bloom.horizon, true))
        .child(button("bloom-vectors-toggle", format!("Cell vectors: {}", if s.bloom.show_vectors { "ON" } else { "OFF" }),
                      s.bloom.show_vectors, |s| s.bloom.show_vectors = !s.bloom.show_vectors))
        .child(button("bloom-ambiguous-toggle", format!("Low-confidence scenarios: {}", if s.bloom.show_ambiguous { "ON" } else { "OFF" }),
                      s.bloom.show_ambiguous, |s| s.bloom.show_ambiguous = !s.bloom.show_ambiguous))
        .child(button("bloom-speed-toggle", format!("Speed labels (km/day): {}", if s.bloom.show_speed { "ON" } else { "OFF" }),
                      s.bloom.show_speed, |s| s.bloom.show_speed = !s.bloom.show_speed))
        .child(note("Cyan: supported match; amber: ambiguous; gray cross: unknown. Arrow lengths are magnified and capped to fit cells; read speed labels/details."))
        .child(button("bloom-find-motion", "Find next moving cell", false, focus_next_cell));
    if let Some(index) = s
        .manifest
        .chlorophyll_frames
        .iter()
        .position(|f| f.date == "2026-08-02")
    {
        panel = panel.child(button(
            "bloom-motion-example",
            "Example: 2026-08-02 (faint-tail preset)",
            false,
            move |s| {
                crate::set_day(s, index);
                s.bloom.adaptive = true;
                s.bloom.threshold.replace_text("0.1");
                s.bloom.edge_floor.replace_text("0.02");
                s.bloom.enhancement.replace_text("10");
                s.bloom.cell_km.replace_text("8");
                s.bloom.show_vectors = true;
                start_bloom(s);
            },
        ));
    }
    let Some(a) = s.bloom.analysis.as_ref() else {
        return panel;
    };
    let supported = a
        .cells
        .iter()
        .filter(|v| v.motion.status == "estimated")
        .count();
    let ambiguous = a
        .cells
        .iter()
        .filter(|v| v.motion.status == "ambiguous")
        .count();
    panel = panel.child(note(format!("{} cells (~{:.1} km): {supported} supported, {ambiguous} ambiguous, {} unknown.",
                                    a.cells.len(), a.cell_km, a.cells.len() - supported - ambiguous)))
        .child(note(format!("Trailing dates: {}", a.window_dates.join(", "))))
        .child(button("bloom-projection-toggle", format!("Experimental +{} day layer: {}", a.horizon,
                    if s.bloom.show_projection { "ON" } else { "OFF" }),
                      s.bloom.show_projection, |s| s.bloom.show_projection = !s.bloom.show_projection))
        .child(note(format!("Projected date: {}. Orange: supported cell scenarios; purple: alternatives (when enabled). Selected patch only.",
                            a.projection_date)))
        .child(note("Straight-line pattern extrapolation, not currents or a validated forecast. Growth/decay is not modeled; uncertain directions are not probabilities."));
    if let Some(patch) = a.patches.get(s.bloom.selected) {
        if patch.projection_path.is_none() && patch.possible_projection_path.is_none() {
            panel = panel.child(note("No usable local trajectories for the selected patch."));
        }
        if patch.clipped_cells > 0 {
            panel = panel.child(note(format!(
                "{} source-cell trajectories stop at land/data boundaries.",
                patch.clipped_cells
            )));
        }
    }
    if let Some(cell) = s
        .bloom
        .hovered_cell
        .or(s.bloom.focused_cell)
        .and_then(|i| a.cells.get(i))
    {
        panel = panel.child(cell_details(cell));
    } else {
        panel = panel.child(note(
            "Hover/click a cell, or find a moving cell, for speed and bearing.",
        ));
    }
    for (name, image) in [
        ("Outline", s.bloom.observed.as_ref()),
        ("Grid", s.bloom.grid.as_ref()),
        ("Projection", s.bloom.projection.as_ref()),
        ("Possible layer", s.bloom.possible_projection.as_ref()),
    ] {
        if let Some(error) = image.and_then(Image::error) {
            panel = panel.child(note(format!("{name} image failed: {error:?}")));
        }
    }
    panel
}

fn cell_details(cell: &Cell) -> El {
    let mut panel = col()
        .w_full()
        .gap(4.0)
        .child(note(format!(
            "Patch {} cell: {} | mean {:.3}, max {:.3} mg/m^3",
            cell.patch_id, cell.motion.status, cell.mean, cell.max
        )))
        .child(note(&cell.motion.reason));
    if let Some(speed) = cell.motion.speed_km_day {
        let direction = cell
            .motion
            .bearing_deg
            .map(|v| format!("{v:.0} deg clockwise from north"))
            .unwrap_or_else(|| "no resolved movement".into());
        panel = panel.child(note(format!("{speed:.1} km/day | {direction}")));
    }
    if let (Some(r), Some(spread)) = (cell.motion.correlation, cell.motion.spread_km) {
        panel = panel.child(note(format!("Min correlation {r:.2}; spread + grid floor {spread:.1} km (not calibrated uncertainty).")));
    }
    for sample in cell.motion.samples.iter().rev() {
        panel = panel.child(note(format!("{} to {}", sample.from_date, sample.to_date)));
    }
    panel
}

fn focus_next_cell(s: &mut State) {
    let Some(a) = s.bloom.analysis.as_ref() else {
        s.bloom.message = "Update analysis before finding movement.".into();
        return;
    };
    let start = s.bloom.focused_cell.map_or(0, |i| i + 1);
    let found = (0..a.cells.len())
        .map(|offset| (start + offset) % a.cells.len())
        .find(|&i| {
            let cell = &a.cells[i];
            cell.motion.speed_km_day.is_some_and(|speed| speed > 0.1)
                && (cell.motion.status == "estimated"
                    || s.bloom.show_ambiguous && cell.motion.status == "ambiguous")
        });
    if let Some(index) = found {
        let cell = &a.cells[index];
        let (x, y, patch_id) = (cell.x, cell.y, cell.patch_id);
        let Some(selected) = a.patches.iter().position(|p| p.id == patch_id) else {
            s.bloom.message = "Motion cell has no matching patch. Update analysis.".into();
            return;
        };
        s.bloom.focused_cell = Some(index);
        s.bloom
            .select(selected, s.cache.as_ref(), s.manifest.map_width);
        s.pan = (
            s.viewport_size.0 / 2.0 - x * s.zoom,
            s.viewport_size.1 / 2.0 - y * s.zoom,
        );
        clamp_pan(s);
    } else {
        s.bloom.message = "No nonzero movement at the displayed confidence level. Enable low-confidence scenarios to explore candidates, or try another date.".into();
    }
}

fn zones_panel(s: &State) -> El {
    let watch = &s.bloom.watch;
    let mut panel = col().w_full().gap(8.0)
        .child(note("EXPERIMENTAL WATCH ONLY. No modeled hit is not an all-clear. Not an intake-safety or toxicity warning system."))
        .child(input(&watch.name, "watch-name", "Zone name", |s| &mut s.bloom.watch.name, false))
        .child(input(&watch.threshold, "watch-threshold", "Watch intensity (mg/m^3; user-defined, not a biological criterion)",
                     |s| &mut s.bloom.watch.threshold, false))
        .child(input(&watch.horizon, "watch-horizon", "Watch horizon: 1-3 days",
                     |s| &mut s.bloom.watch.horizon, false))
        .child(button("watch-draw", if watch.drawing { "Cancel zone drawing" } else { "Draw a red zone (drag a loop)" },
                      watch.drawing, |s| {
            if s.bloom.watch.drawing {
                s.bloom.watch.finish(true);
            } else if s.has_bundle {
                s.playing = false;
                if s.world_mode { s.world_mode = false; reset_map(s); }
                s.bloom.watch.begin();
            } else {
                s.bloom.watch.message = "Load a local bundle before drawing.".into();
            }
        }))
        .child(button("watch-apply", "Apply settings to selected zone", false, |s| {
            if s.bloom.watch.apply() { start_bloom(s); }
        }))
        .child(input(&watch.radius, "watch-radius", "Plant-circle radius: 1-50 km",
                     |s| &mut s.bloom.watch.radius, false))
        .child(button("watch-add-plants", "Add circles at Israeli desalination pins", false, |s| {
            let size = [s.manifest.map_width, s.manifest.map_height];
            let plants = s.manifest.facilities.iter().filter(|p| {
                p.kind == "desalination" && p.country.as_deref() == Some("Israel")
            }).map(|p| (p.name.clone(), map_to_geo([p.x, p.y], s.manifest.map_bbox, size))).collect();
            if s.bloom.watch.add_circles(plants) { start_bloom(s); }
        }))
        .child(note(&watch.message))
        .child(note("Zone edits trigger reanalysis. Date changes recheck after scrubbing/playback pauses. Facility pins are not verified seawater intake coordinates."));
    for (index, zone) in watch.zones.iter().enumerate() {
        let alert = s
            .bloom
            .analysis
            .as_ref()
            .and_then(|a| a.alerts.iter().find(|v| v.zone_id == zone.id));
        panel = panel.child(button(
            &format!("watch-select-{}", zone.id),
            format!(
                "{} | {:.3} mg/m^3 | {} days",
                zone.name, zone.threshold, zone.horizon
            ),
            watch.selected == Some(index),
            move |s| s.bloom.watch.select(index),
        ));
        if let Some(alert) = alert {
            panel = panel.child(
                text(format!("{}: {}", alert.status.to_uppercase(), alert.reason))
                    .w_full()
                    .wrap()
                    .font(type_::LABEL)
                    .color(c(alert_color(&alert.status))),
            );
            if let Some(day) = alert.arrival_day {
                panel = panel.child(note(format!(
                    "{}: {} ({}), threshold {:.3}, horizon {} days",
                    alert.name,
                    if day == 0 {
                        "present now".into()
                    } else {
                        format!("within {day} day(s)")
                    },
                    alert.arrival_date.as_deref().unwrap_or("date unavailable"),
                    alert.threshold,
                    alert.horizon
                )));
            }
        } else {
            panel = panel.child(note(
                "UNKNOWN: analysis has not evaluated this zone for the displayed date.",
            ));
        }
        panel = panel.child(button(
            &format!("watch-remove-{}", zone.id),
            "Remove this zone",
            false,
            move |s| {
                if s.bloom.watch.remove(index) {
                    start_bloom(s);
                }
            },
        ));
    }
    panel
}

fn alert_color(status: &str) -> &'static str {
    match status {
        "observed" | "warning" => "#ff6262",
        "possible" => "#ffc266",
        _ => "#a0a8b8",
    }
}

pub fn overlay(s: &State, width: f32, height: f32) -> El {
    let mut group = el().absolute(0.0, 0.0).w(width).h(height);
    let Some(a) = s.bloom.analysis.as_ref() else {
        return group;
    };
    if s.bloom.show_projection {
        for image in [
            s.bloom.projection.as_ref(),
            if s.bloom.show_ambiguous {
                s.bloom.possible_projection.as_ref()
            } else {
                None
            },
        ]
        .into_iter()
        .flatten()
        {
            group = group.child(
                el().absolute(0.0, 0.0)
                    .w(width)
                    .h(height)
                    .pixels_fit(image.pixels(), SurfaceFit::Fill),
            );
        }
    }
    if s.bloom.show_observed {
        if let Some(image) = s.bloom.observed.as_ref() {
            group = group.child(
                el().absolute(0.0, 0.0)
                    .w(width)
                    .h(height)
                    .pixels_fit(image.pixels(), SurfaceFit::Fill),
            );
        }
    }
    if s.bloom.show_vectors {
        if let Some(grid) = s.bloom.grid.as_ref() {
            group = group.child(
                el().absolute(0.0, 0.0)
                    .w(width)
                    .h(height)
                    .opacity(0.25)
                    .pixels_fit(grid.pixels(), SurfaceFit::Fill),
            );
        }
        group = group.child(vectors(s, width, height));
    }
    if s.bloom.show_observed && !s.bloom.watch.drawing {
        for (index, patch) in a.patches.iter().enumerate() {
            group = group.child(
                el().key(&format!("bloom-marker-{}", patch.id))
                    .absolute(patch.x * s.zoom - 9.0, patch.y * s.zoom - 9.0)
                    .size(22.0, 22.0)
                    .radius(11.0)
                    .fill(c(if index == s.bloom.selected {
                        "#ae681a"
                    } else {
                        "#153d48"
                    }))
                    .border(1.0, c("#5af5ff"))
                    .label(format!("Select potential bloom patch {}", patch.id))
                    .on_press(move |s: &mut State| {
                        s.bloom
                            .select(index, s.cache.as_ref(), s.manifest.map_width);
                    })
                    .child(
                        text(patch.id.to_string())
                            .font(type_::LABEL)
                            .color(c(TEXT_PRIMARY)),
                    ),
            );
        }
    }
    group
}

fn vectors(s: &State, width: f32, height: f32) -> El {
    let mut group = el().absolute(0.0, 0.0).w(width).h(height);
    let Some(a) = s.bloom.analysis.as_ref() else {
        return group;
    };
    let mut shape = Shape::new();
    for (index, cell) in a.cells.iter().enumerate() {
        let ambiguous = cell.motion.status == "ambiguous";
        if ambiguous && !s.bloom.show_ambiguous {
            continue;
        }
        let (x, y) = (cell.x * s.zoom, cell.y * s.zoom);
        let color = c(if ambiguous { "#ffbf60" } else { "#6be9ff" });
        if let (Some(dx), Some(dy)) = (cell.motion.map_dx, cell.motion.map_dy) {
            let (mut dx, mut dy) = (dx * s.zoom * 3.0, dy * s.zoom * 3.0);
            let length = dx.hypot(dy);
            if length > 0.01 {
                let cap = (cell.width.min(cell.height) * s.zoom).clamp(7.0, 24.0);
                let scale = length.clamp(5.0, cap) / length;
                dx *= scale;
                dy *= scale;
                let (ux, uy) = (dx / dx.hypot(dy), dy / dx.hypot(dy));
                let head = dx.hypot(dy).min(5.0);
                shape = shape
                    .stroke(
                        vec![[x - dx / 2.0, y - dy / 2.0], [x + dx / 2.0, y + dy / 2.0]],
                        1.2,
                        color,
                    )
                    .stroke(
                        vec![
                            [
                                x + dx / 2.0 - head * ux + head * uy * 0.5,
                                y + dy / 2.0 - head * uy - head * ux * 0.5,
                            ],
                            [x + dx / 2.0, y + dy / 2.0],
                            [
                                x + dx / 2.0 - head * ux - head * uy * 0.5,
                                y + dy / 2.0 - head * uy + head * ux * 0.5,
                            ],
                        ],
                        1.2,
                        color,
                    );
            } else {
                shape = shape.stroke(vec![[x - 1.0, y], [x + 1.0, y]], 2.0, color);
            }
        } else {
            shape = shape
                .stroke(
                    vec![[x - 2.0, y - 2.0], [x + 2.0, y + 2.0]],
                    1.0,
                    c("#8490a2"),
                )
                .stroke(
                    vec![[x - 2.0, y + 2.0], [x + 2.0, y - 2.0]],
                    1.0,
                    c("#8490a2"),
                );
        }
        if s.bloom.focused_cell == Some(index) || s.bloom.hovered_cell == Some(index) {
            shape = shape.stroke(
                vec![
                    [x - 7.0, y - 7.0],
                    [x + 7.0, y - 7.0],
                    [x + 7.0, y + 7.0],
                    [x - 7.0, y + 7.0],
                    [x - 7.0, y - 7.0],
                ],
                1.5,
                c("#ffffff"),
            );
        }
        if s.bloom.show_speed {
            if let Some(speed) = cell.motion.speed_km_day {
                group = group.child(
                    text(format!("{speed:.1}{}", if ambiguous { "?" } else { "" }))
                        .absolute(x + 3.0, y + 3.0)
                        .font(type_::LABEL)
                        .color(color),
                );
            }
        }
        if !s.bloom.watch.drawing {
            let (w, h) = (
                (cell.width * s.zoom).clamp(6.0, 30.0),
                (cell.height * s.zoom).clamp(6.0, 30.0),
            );
            group = group.child(
                el().key(&format!("bloom-cell-{index}"))
                    .absolute(x - w / 2.0, y - h / 2.0)
                    .w(w)
                    .h(h)
                    .label(format!(
                        "Patch {} cell: {}, speed {:?} km/day",
                        cell.patch_id, cell.motion.status, cell.motion.speed_km_day
                    ))
                    .on_hover_change::<State>(move |s, inside, _| {
                        if inside {
                            s.bloom.hovered_cell = Some(index);
                        } else if s.bloom.hovered_cell == Some(index) {
                            s.bloom.hovered_cell = None;
                        }
                    })
                    .on_press(move |s: &mut State| {
                        let patch = s.bloom.analysis.as_ref().and_then(|a| {
                            a.cells.get(index).and_then(|cell| {
                                a.patches.iter().position(|p| p.id == cell.patch_id)
                            })
                        });
                        if let Some(patch) = patch {
                            s.bloom.focused_cell = Some(index);
                            s.bloom.tab = Tab::Motion;
                            s.bloom
                                .select(patch, s.cache.as_ref(), s.manifest.map_width);
                        } else {
                            s.bloom.message =
                                "Cell selection expired. Select a current cell or update analysis."
                                    .into();
                        }
                    }),
            );
        }
    }
    group.child(canvas(shape).absolute(0.0, 0.0).w(width).h(height))
}

pub fn zones_overlay(s: &State, width: f32, height: f32) -> El {
    let mut group = el().absolute(0.0, 0.0).w(width).h(height);
    let mut shape = Shape::new();
    let size = [s.manifest.map_width, s.manifest.map_height];
    for zone in &s.bloom.watch.zones {
        let points: Vec<[f32; 2]> = zone
            .polygon
            .iter()
            .map(|&p| {
                let p = geo_to_map(p, s.manifest.map_bbox, size);
                [p[0] * s.zoom, p[1] * s.zoom]
            })
            .collect();
        let alert = s
            .bloom
            .analysis
            .as_ref()
            .and_then(|a| a.alerts.iter().find(|v| v.zone_id == zone.id));
        let status = alert.map_or("unknown", |a| a.status.as_str());
        let fill = match status {
            "observed" | "warning" => "#ff333344",
            "possible" => "#ffb43333",
            _ => "#ff333310",
        };
        shape = shape.fill(points.clone(), c(fill));
        let mut closed = points.clone();
        if let Some(first) = points.first() {
            closed.push(*first);
        }
        shape = shape.stroke(closed, 1.8, c("#ff6666"));
        if let Some(point) = points.first() {
            group = group.child(
                text(format!("{}: {}", zone.name, status.to_uppercase()))
                    .absolute(point[0] + 4.0, point[1])
                    .font(type_::LABEL)
                    .color(c(alert_color(status))),
            );
        }
    }
    if !s.bloom.watch.draft.is_empty() {
        let points = s
            .bloom
            .watch
            .draft
            .iter()
            .map(|&p| {
                let p = geo_to_map(p, s.manifest.map_bbox, size);
                [p[0] * s.zoom, p[1] * s.zoom]
            })
            .collect::<Vec<_>>();
        shape = shape.stroke(points, 2.0, c("#ffb0b0"));
    }
    group.child(canvas(shape).absolute(0.0, 0.0).w(width).h(height))
}

pub fn draw_zone(s: &mut State, drag: &Drag) {
    if drag.phase == Phase::Down {
        s.bloom.watch.draft.clear();
    }
    let point = map_to_geo(
        [(drag.x - s.pan.0) / s.zoom, (drag.y - s.pan.1) / s.zoom],
        s.manifest.map_bbox,
        [s.manifest.map_width, s.manifest.map_height],
    );
    let should_add = s.bloom.watch.draft.last().is_none_or(|&last| {
        let old = geo_to_map(
            last,
            s.manifest.map_bbox,
            [s.manifest.map_width, s.manifest.map_height],
        );
        let new = geo_to_map(
            point,
            s.manifest.map_bbox,
            [s.manifest.map_width, s.manifest.map_height],
        );
        (old[0] - new[0]).hypot(old[1] - new[1]) * s.zoom >= 3.0
    });
    if should_add && s.bloom.watch.draft.len() <= 512 {
        s.bloom.watch.draft.push(point);
    }
    if drag.phase == Phase::Up && s.bloom.watch.finish(drag.cancelled()) {
        start_bloom(s);
    }
}

pub fn badge(s: &State) -> El {
    if s.world_mode {
        return el();
    }
    let mut badge = col().absolute(16.0, 16.0).w(390.0).gap(6.0);
    if s.bloom.watch.drawing {
        return badge.child(note(
            "DRAWING WATCH ZONE: drag a simple loop and release. Cancel from the Zones tab.",
        ));
    }
    if let Some(a) = s.bloom.analysis.as_ref() {
        if s.bloom.show_projection {
            if let Some(patch) = a.patches.get(s.bloom.selected) {
                if patch.projection_path.is_some()
                    || s.bloom.show_ambiguous && patch.possible_projection_path.is_some()
                {
                    badge = badge.child(
                        col()
                            .padding(9.0)
                            .radius(8.0)
                            .fill(c(PANEL_BG_SOLID))
                            .child(
                                text(format!(
                                    "EXPERIMENTAL +{} day: {} | Patch {}",
                                    a.horizon, a.projection_date, patch.id
                                ))
                                .wrap()
                                .font(type_::LABEL)
                                .color(c("#ffb446")),
                            )
                            .child(note(format!(
                                "Based on {}. Orange supported; purple uncertain. Not a forecast.",
                                a.date
                            ))),
                    );
                }
            }
        }
        if !s.bloom.watch.zones.is_empty() {
            let warning = a
                .alerts
                .iter()
                .filter(|v| v.status == "observed" || v.status == "warning")
                .count();
            let possible = a.alerts.iter().filter(|v| v.status == "possible").count();
            let unknown = a.alerts.iter().filter(|v| v.status == "unknown").count();
            badge = badge.child(
                col()
                    .padding(9.0)
                    .radius(8.0)
                    .fill(c(PANEL_BG_SOLID))
                    .child(
                        text(format!(
                            "WATCH {}: {warning} alert(s), {possible} possible, {unknown} unknown",
                            a.date
                        ))
                        .wrap()
                        .font(type_::LABEL)
                        .color(c(if warning > 0 {
                            "#ff6262"
                        } else if possible > 0 {
                            "#ffc266"
                        } else {
                            TEXT_MUTED
                        })),
                    )
                    .child(note(
                        "Experimental pattern scenarios, 1-3 days. No hit is NOT an all-clear.",
                    )),
            );
        }
    } else if !s.bloom.watch.zones.is_empty() {
        badge = badge.child(col().padding(9.0).radius(8.0).fill(c(PANEL_BG_SOLID))
            .child(note("WATCH: UNKNOWN. Waiting for analysis of the displayed date; pause playback to update.")));
    }
    badge
}
