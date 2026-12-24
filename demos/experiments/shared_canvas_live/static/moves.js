// Works out where the player's moves take them. It imports nothing, so that
// tests/isolated/test_shared_canvas_live.py can run it.

function clamp(value, low, high) {
  return Math.min(high, Math.max(low, value));
}

function passesNear(rules, x1, y1, x2, y2, coin) {
  let sx = x2 - x1;
  let sy = y2 - y1;
  let length = sx * sx + sy * sy;
  let along = length === 0 ? 0 : ((coin.x - x1) * sx + (coin.y - y1) * sy) / length;
  along = clamp(along, 0, 1);
  let px = x1 + along * sx - coin.x;
  let py = y1 + along * sy - coin.y;
  return px * px + py * py <= rules.reach * rules.reach;
}

// Does to a view what experiment.py's advance does to the state, in the same
// order, so the prediction lands where the game does. rules is experiment.py's
// RULES.
export function advance(rules, view, you, dx, dy, seconds) {
  let player = view.players[you];
  let low = rules.player_radius;
  let high = rules.size - rules.player_radius;
  let scale = dx !== 0 && dy !== 0 ? rules.diagonal : 1;
  let ax = rules.acceleration * dx * scale;
  let ay = rules.acceleration * dy * scale;
  let elapsed = 0;
  while (elapsed < seconds) {
    let dt = Math.min(rules.step, seconds - elapsed);
    elapsed += dt;
    let x = player.x;
    let y = player.y;
    player.vx += (ax - rules.drag * player.vx) * dt;
    player.vy += (ay - rules.drag * player.vy) * dt;
    player.x += player.vx * dt;
    player.y += player.vy * dt;
    if (!(low <= player.x && player.x <= high)) {
      player.x = clamp(player.x, low, high);
      player.vx = 0;
    }
    if (!(low <= player.y && player.y <= high)) {
      player.y = clamp(player.y, low, high);
      player.vy = 0;
    }
    let speedSquared = player.vx * player.vx + player.vy * player.vy;
    if (dx === 0 && dy === 0 && speedSquared < rules.stop_speed * rules.stop_speed) {
      player.vx = player.vy = 0;
    }
    view.coins = view.coins.filter((coin) => {
      if (passesNear(rules, x, y, player.x, player.y, coin)) {
        player.coins += 1;
        return false;
      }
      return true;
    });
  }
}
