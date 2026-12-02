/** Token sprite helpers for the 3D VTT. */

import { feetToWorld } from '../geometry.js';

export const FLY_HEIGHT = 0.78;
export const FLY_BOB = 0.055;
export const PRONE_LIFT = 0.035;

export function tokenAssetUrl(filename) {
  if (!filename) return null;
  const text = String(filename);
  if (text.startsWith('http') || text.startsWith('/')) return text;
  return `/assets/${text}`;
}

export function isPronePose(entity = {}) {
  return Boolean(entity.prone || entity.dead || entity.unconscious);
}

export function isFlyingPose(entity = {}) {
  return Boolean(entity.flying) && !isPronePose(entity);
}

/**
 * Standing disc / hover height for the token group.
 *
 * Flyers hover at their actual hover altitude (`entity.altitude_ft` feet
 * above the cell floor, docs/ELEVATION.md), with a minimum clearance so a
 * just-born flyer still reads as hovering; altitude converts to world units
 * through the map's feet-per-grid scale.
 */
export function tokenBaseY(entity = {}, { stairY = 0, cellSize, feetPerGrid = 5 } = {}) {
  const lift = Number(stairY);
  const surface = Number.isFinite(lift) ? lift : 0;
  if (entity.mount_uid) {
    const mountY = tokenBaseY({ flying: entity.mount_flying, altitude_ft: entity.mount_altitude_ft },
      { stairY: surface, cellSize, feetPerGrid });
    return mountY + 0.65 * Math.max(1, Number(entity.mount_size) || 1) * (Number(cellSize) || 1);
  }
  if (!isFlyingPose(entity)) return surface;
  const altFt = Number(entity.altitude_ft) || 0;
  const altY = altFt > 0 ? feetToWorld(altFt, feetPerGrid, cellSize) : 0;
  return Math.max(FLY_HEIGHT, altY) + surface;
}

export function tokenCenterOffset(entity = {}) {
  return (Math.max(1, Number(entity.mount_size || entity.size) || 1) - 1) * 0.5;
}

export function mountedNameplateOffset(entity = {}, carriesRider = false) {
  if (entity.mount_uid) return 72;
  return carriesRider ? -72 : 0;
}

export function tokenBillboardHeight(entity = {}, size = 1) {
  if (isPronePose(entity)) return PRONE_LIFT;
  return 0.55 * Math.max(1, Number(size) || 1);
}
