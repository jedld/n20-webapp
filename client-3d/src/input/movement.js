/** Movement-mode helpers. */

export function pathReaches(path, x, y) {
  if (!Array.isArray(path) || !path.length) return false;
  const last = path[path.length - 1];
  return Number(last[0]) === Number(x) && Number(last[1]) === Number(y);
}

/**
 * Return one difficult-terrain flag per route segment. Server terrain metadata
 * is route-indexed so loops retain direction-specific styling; the coordinate
 * fallback keeps older, segment-only metadata usable.
 */
export function movementTerrainStyles(path, terrainInfo) {
  if (!Array.isArray(path) || path.length < 2 || !Array.isArray(terrainInfo)) return null;
  const indexed = terrainInfo.length === path.length;
  const lookup = new Map();
  if (!indexed) {
    for (const info of terrainInfo) {
      if (info) lookup.set(`${info.x},${info.y}`, !!info.difficult);
    }
  }
  const styles = [];
  for (let i = 1; i < path.length; i += 1) {
    if (indexed) {
      styles.push(!!terrainInfo[i]?.difficult);
    } else {
      styles.push(lookup.get(`${path[i][0]},${path[i][1]}`) === true);
    }
  }
  return styles;
}

/**
 * Return render colors and whether they match the route. Current server
 * responses align path_colors with the joined full route; older responses may
 * omit it, which retains the original green/solid rendering behavior.
 */
export function movementPathColorInfo(path, segmentColors) {
  const count = Array.isArray(path) ? Math.max(0, path.length - 1) : 0;
  if (!Array.isArray(segmentColors)) return { colors: null, valid: true };
  if (segmentColors.length !== count) {
    return { colors: Array(count).fill('unreachable'), valid: false };
  }
  return { colors: segmentColors.slice(), valid: true };
}

/**
 * Whether a preview is executable with the movement currently available.
 * Yellow (Dash) and red routes remain visible but are not ordinary moves.
 * A malformed color array fails closed instead of shifting statuses onto the
 * wrong segments. Legacy responses without colors keep their old behavior.
 */
export function movementPathReachable(data, fullPath) {
  if (!data || data.reachable === false || data.can_move === false
      || data.placeable === false || !Array.isArray(fullPath) || fullPath.length < 2) {
    return false;
  }
  if (Array.isArray(data.path_colors)) {
    if (data.path_colors.length !== fullPath.length - 1) return false;
    if (data.path_colors.some((status) => status === 'dash' || status === 'unreachable')) {
      return false;
    }
    return data.reachable === true;
  }
  return data.reachable !== false;
}

/** Join an accumulated route and a new A* segment without duplicating their pivot. */
export function joinPathSegment(accumulated, segment) {
  const base = Array.isArray(accumulated) ? accumulated.slice() : [];
  const tail = Array.isArray(segment) ? segment.slice() : [];
  if (!base.length) return tail;
  if (!tail.length) return base;
  const pivot = base[base.length - 1];
  const start = tail[0];
  if (Number(pivot[0]) === Number(start[0]) && Number(pivot[1]) === Number(start[1])) {
    base.pop();
  }
  return base.concat(tail);
}
