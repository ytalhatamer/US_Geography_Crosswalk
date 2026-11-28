// MapLibre map: one PMTiles vector source per geography (layer "areas", props geoid + name).
import * as maplibregl from "maplibre-gl";
import { Protocol } from "pmtiles";

import { BASEMAP, GEO, HOME_BOUNDS, TILES } from "./config.js";

maplibregl.addProtocol("pmtiles", new Protocol().tile);

const SOURCE_LAYER = "areas";
const src = (token) => `src-${token}`;
const bboxCache = new Map();

/** geoid -> [w, s, e, n], from frontend/tiles/bbox/{token}.json (loaded on first use). */
export function bboxIndex(token) {
  if (!bboxCache.has(token)) {
    bboxCache.set(token, fetch(`${TILES}/bbox/${token}.json`).then((r) => (r.ok ? r.json() : {})));
  }
  return bboxCache.get(token);
}

export class CrosswalkMap {
  /**
   * @param {HTMLElement} container
   * @param {{onSelect: (token: string, geoid: string, name: string) => void,
   *          onView: (zoom: number) => void}} handlers
   */
  constructor(container, { onSelect, onView }) {
    this.active = null;
    this.selected = null;   // {token, geoid}
    this.overlay = null;    // token
    this.hovered = null;    // {token, geoid}
    this.map = new maplibregl.Map({
      container,
      style: BASEMAP,
      bounds: HOME_BOUNDS,
      fitBoundsOptions: { padding: 20 },
      attributionControl: { compact: true, customAttribution: "Boundaries: US Census Bureau" },
    });
    this.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
    this.map.addControl(new maplibregl.ScaleControl({ unit: "imperial" }), "bottom-left");
    this.popup = new maplibregl.Popup({ closeButton: false, closeOnClick: false, className: "hover-tip" });
    this.loaded = new Promise((resolve) => this.map.once("load", resolve));

    this.map.on("click", (e) => {
      const feature = this.#activeFeatureAt(e.point);
      if (feature) onSelect(this.active, String(feature.properties.geoid), feature.properties.name);
    });
    this.map.on("mousemove", (e) => this.#hover(e));
    this.map.on("mouseout", () => this.#hover(null));
    this.map.on("moveend", () => onView(this.map.getZoom()));
  }

  #ensureSource(token) {
    if (!this.map.getSource(src(token))) {
      this.map.addSource(src(token), {
        type: "vector",
        url: `pmtiles://${location.origin}${TILES}/${token}.pmtiles`,
        promoteId: "geoid",
      });
    }
  }

  #addLayer(spec) {
    if (!this.map.getLayer(spec.id)) this.map.addLayer(spec);
  }

  #activeFeatureAt(point) {
    if (!this.active || !this.map.getLayer(`fill-${this.active}`)) return null;
    const [feature] = this.map.queryRenderedFeatures(point, { layers: [`fill-${this.active}`] });
    return feature ?? null;
  }

  #hover(e) {
    const feature = e && this.#activeFeatureAt(e.point);
    const key = feature ? { token: this.active, geoid: String(feature.properties.geoid) } : null;
    if (this.hovered && (!key || key.geoid !== this.hovered.geoid || key.token !== this.hovered.token)) {
      this.#state(this.hovered, { hover: false });
    }
    this.hovered = key;
    this.map.getCanvas().style.cursor = feature ? "pointer" : "";
    if (!feature) return this.popup.remove();
    this.#state(key, { hover: true });
    this.popup.setLngLat(e.lngLat).setText(feature.properties.name).addTo(this.map);
  }

  #state({ token, geoid }, state) {
    if (this.map.getSource(src(token))) {
      this.map.setFeatureState({ source: src(token), sourceLayer: SOURCE_LAYER, id: geoid }, state);
    }
  }

  /** Show `token` as the clickable layer. */
  async setActive(token) {
    await this.loaded;
    const geo = GEO[token];
    if (!geo.drawable) return;
    this.#ensureSource(token);
    const flag = (name) => ["boolean", ["feature-state", name], false];
    this.#addLayer({
      id: `fill-${token}`, type: "fill", source: src(token), "source-layer": SOURCE_LAYER,
      paint: {
        "fill-color": geo.color,
        "fill-opacity": ["case", flag("selected"), 0.45, flag("hover"), 0.3, 0.06],
      },
    });
    this.#addLayer({
      id: `line-${token}`, type: "line", source: src(token), "source-layer": SOURCE_LAYER,
      paint: {
        "line-color": geo.color,
        // ["zoom"] is only allowed at the top of an interpolate/step, so the selected case goes in each stop.
        "line-width": ["interpolate", ["linear"], ["zoom"],
          4, ["case", flag("selected"), 3, 0.3], 10, ["case", flag("selected"), 3, 1.2]],
      },
    });
    for (const layer of this.map.getStyle().layers) {
      if (/^(fill|line)-/.test(layer.id)) {
        this.map.setLayoutProperty(layer.id, "visibility", layer.id.endsWith(`-${token}`) ? "visible" : "none");
      }
    }
    this.#raiseOverlay();
    this.active = token;
  }

  /** Highlight one area (drawn when its geography is the active layer). */
  select(token, geoid) {
    if (this.selected) this.#state(this.selected, { selected: false });
    this.selected = geoid ? { token, geoid } : null;
    if (this.selected) this.#state(this.selected, { selected: true });
  }

  /**
   * Draw the target geography's areas that overlap the selection, shaded by `shares`
   * (geoid -> 0..1). Replaces any previous overlay.
   */
  async showOverlay(token, shares) {
    await this.loaded;
    this.clearOverlay();
    const geo = GEO[token];
    if (!geo?.drawable || !shares.size) return;
    this.#ensureSource(token);
    const ids = [...shares.keys()];
    const opacity = ["match", ["get", "geoid"]];
    for (const [geoid, share] of shares) opacity.push(geoid, 0.12 + 0.5 * Math.min(1, share ?? 0));
    opacity.push(0);
    const filter = ["in", ["get", "geoid"], ["literal", ids]];
    this.map.addLayer({
      id: "overlay-fill", type: "fill", source: src(token), "source-layer": SOURCE_LAYER, filter,
      paint: { "fill-color": geo.color, "fill-opacity": opacity },
    });
    this.map.addLayer({
      id: "overlay-line", type: "line", source: src(token), "source-layer": SOURCE_LAYER, filter,
      paint: { "line-color": geo.color, "line-width": 2, "line-dasharray": [2, 1] },
    });
    this.overlay = token;
  }

  clearOverlay() {
    for (const id of ["overlay-fill", "overlay-line"]) if (this.map.getLayer(id)) this.map.removeLayer(id);
    this.overlay = null;
  }

  #raiseOverlay() {
    for (const id of ["overlay-fill", "overlay-line"]) if (this.map.getLayer(id)) this.map.moveLayer(id);
  }

  /**
   * Fit the view to these areas (bounding boxes from the bbox index), never zooming out past
   * the geography's first tile zoom so its boundaries stay visible.
   */
  async fitTo(token, geoids, { maxZoom = 12 } = {}) {
    const index = await bboxIndex(token);
    const boxes = geoids.map((g) => index[g]).filter(Boolean);
    if (!boxes.length) return false;
    const [w, s, e, n] = boxes.reduce((b, box) => [
      Math.min(b[0], box[0]), Math.min(b[1], box[1]), Math.max(b[2], box[2]), Math.max(b[3], box[3])],
    [Infinity, Infinity, -Infinity, -Infinity]);
    const camera = this.map.cameraForBounds([[w, s], [e, n]], { padding: 60, maxZoom });
    if (!camera) return false;
    this.map.easeTo({ ...camera, zoom: Math.max(camera.zoom, GEO[token].minZoom), duration: 800 });
    return true;
  }
}
