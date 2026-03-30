const http = require("http");
const fs = require("fs");
const path = require("path");
const { spawn } = require("child_process");

const PORT = process.env.PORT || 3001;
const DATA_DIR = path.join(__dirname, "..", "data");
const PUBLIC_DIR = path.join(__dirname, "..", "public");
const LOG_FILE = path.join(DATA_DIR, "app.log");
const ALLOWED_ORIGIN = process.env.ALLOWED_ORIGIN || "http://localhost:3001";
const API_KEY = process.env.SCRAPER_API_KEY || "changeme123";
const MAX_BODY_SIZE = 1024 * 1024; // 1MB

// Security Headers
const securityHeaders = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "X-XSS-Protection": "1; mode=block",
  "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
  "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval' https://unpkg.com https://cdnjs.cloudflare.com; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; img-src 'self' data: https://vehicle-images.carscommerce.inc https://*.cloudfront.net; connect-src 'self'",
};

// ──────── Logging System ────────
const MAX_MEMORY_LOGS = 2000;
const logs = [];

function addLog(level, category, message, meta = {}) {
  const entry = {
    id: Date.now() + "-" + Math.random().toString(36).slice(2, 8),
    timestamp: new Date().toISOString(),
    level, // info, warn, error, success, debug
    category, // scrape, server, api, inventory
    message,
    meta,
  };
  logs.push(entry);
  if (logs.length > MAX_MEMORY_LOGS) logs.splice(0, logs.length - MAX_MEMORY_LOGS);

  // Also write to disk
  const line = `[${entry.timestamp}] [${level.toUpperCase()}] [${category}] ${message}${Object.keys(meta).length ? " | " + JSON.stringify(meta) : ""}\n`;
  fs.appendFile(LOG_FILE, line, () => {});

  // Console
  const prefix = { error: "\x1b[31m", warn: "\x1b[33m", success: "\x1b[32m", info: "\x1b[36m", debug: "\x1b[90m" }[level] || "";
  console.log(`${prefix}[${category}] ${message}\x1b[0m`);
}

// ──────── Scrape State ────────
const scrapeState = {
  status: "idle", // idle, running, done, error
  startedAt: null,
  finishedAt: null,
  progress: { current: 0, total: 0, phase: "" },
  output: [],
  errors: [],
  lastResult: null,
};

// ──────── MIME ────────
const MIME_TYPES = {
  ".html": "text/html", ".js": "application/javascript", ".css": "text/css",
  ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg", ".gif": "image/gif", ".svg": "image/svg+xml",
  ".webp": "image/webp", ".ico": "image/x-icon",
};

function sendJSON(res, data, status = 200) {
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": ALLOWED_ORIGIN,
    "Access-Control-Allow-Headers": "Origin, X-Requested-With, Content-Type, Accept, x-api-key",
    ...securityHeaders,
  });
  res.end(JSON.stringify(data));
}

function serveStatic(res, filePath, baseDir = PUBLIC_DIR) {
  // Path traversal protection
  const resolvedPath = path.resolve(filePath);
  const resolvedBase = path.resolve(baseDir);
  if (!resolvedPath.startsWith(resolvedBase)) {
    res.writeHead(403, { ...securityHeaders });
    res.end("Forbidden");
    return;
  }

  const ext = path.extname(filePath).toLowerCase();
  const contentType = MIME_TYPES[ext] || "application/octet-stream";
  fs.readFile(filePath, (err, data) => {
    if (err) { res.writeHead(404, { ...securityHeaders }); res.end("Not found"); return; }
    res.writeHead(200, { "Content-Type": contentType, ...securityHeaders });
    res.end(data);
  });
}

function loadInventory() {
  return new Promise((resolve) => {
    const dataPath = path.join(DATA_DIR, "inventory.json");
    if (!fs.existsSync(dataPath)) return resolve(null);
    fs.readFile(dataPath, "utf8", (err, data) => {
      if (err) {
        addLog("error", "inventory", "Failed to read inventory.json", { error: err.message });
        return resolve(null);
      }
      try {
        resolve(JSON.parse(data));
      } catch (e) {
        addLog("error", "inventory", "Failed to parse inventory.json", { error: e.message });
        resolve(null);
      }
    });
  });
}

// ──────── Parse scraper output for progress ────────
function parseScrapeOutput(line) {
  // The scraper prints progress like: "[3/1004] Fetching images for 2024 BMW..."
  const progressMatch = line.match(/\[(\d+)\/(\d+)\]/);
  if (progressMatch) {
    scrapeState.progress.current = parseInt(progressMatch[1]);
    scrapeState.progress.total = parseInt(progressMatch[2]);
  }
  if (line.includes("Fetching all vehicles")) scrapeState.progress.phase = "fetching_vehicles";
  else if (line.includes("Fetching images") || line.includes("Scraping images")) scrapeState.progress.phase = "scraping_images";
  else if (line.includes("Writing") || line.includes("Saving")) scrapeState.progress.phase = "saving";
  else if (line.includes("Complete") || line.includes("Done")) scrapeState.progress.phase = "done";
}

// ──────── API Handler ────────
async function handleAPI(req, res, pathname, query) {

  // ──── LOGS ────
  // GET /api/logs
  if (pathname === "/api/logs" && req.method === "GET") {
    const level = query.level || "";
    const category = query.category || "";
    const limit = parseInt(query.limit) || 200;
    const since = query.since || "";

    let filtered = logs;
    if (level) filtered = filtered.filter(l => l.level === level);
    if (category) filtered = filtered.filter(l => l.category === category);
    if (since) filtered = filtered.filter(l => l.timestamp > since);

    return sendJSON(res, {
      total: filtered.length,
      logs: filtered.slice(-limit),
    });
  }

  // GET /api/logs/file  (last N lines of disk log)
  if (pathname === "/api/logs/file" && req.method === "GET") {
    const lines = parseInt(query.lines) || 100;
    try {
      if (!fs.existsSync(LOG_FILE)) return sendJSON(res, { lines: [] });
      const content = fs.readFileSync(LOG_FILE, "utf8");
      const all = content.split("\n").filter(Boolean);
      return sendJSON(res, { total: all.length, lines: all.slice(-lines) });
    } catch (e) {
      return sendJSON(res, { lines: [], error: e.message });
    }
  }

  // DELETE /api/logs  (clear logs)
  if (pathname === "/api/logs" && req.method === "DELETE") {
    // Check API key
    const apiKey = req.headers["x-api-key"];
    if (apiKey !== API_KEY) {
      return sendJSON(res, { error: "Unauthorized" }, 401);
    }

    logs.length = 0;
    try { fs.writeFileSync(LOG_FILE, ""); } catch (e) {}
    addLog("info", "server", "Logs cleared");
    return sendJSON(res, { message: "Logs cleared" });
  }

  // ──── SCRAPE ────
  // GET /api/scrape/status
  if (pathname === "/api/scrape/status" && req.method === "GET") {
    return sendJSON(res, {
      status: scrapeState.status,
      startedAt: scrapeState.startedAt,
      finishedAt: scrapeState.finishedAt,
      progress: scrapeState.progress,
      output: scrapeState.output.slice(-80),
      errors: scrapeState.errors.slice(-20),
      lastResult: scrapeState.lastResult,
      filters: scrapeState.filters || {},
    });
  }

  // POST /api/scrape
  if (pathname === "/api/scrape" && req.method === "POST") {
    // Check API key
    const apiKey = req.headers["x-api-key"];
    if (apiKey !== API_KEY) {
      return sendJSON(res, { error: "Unauthorized" }, 401);
    }

    if (scrapeState.status === "running") {
      return sendJSON(res, { message: "Scrape already running", status: "running" });
    }

    // Read POST body for filter params with size limit
    let body = "";
    let bodySize = 0;
    req.on("data", (chunk) => {
      bodySize += chunk.length;
      if (bodySize > MAX_BODY_SIZE) {
        req.pause();
        return sendJSON(res, { error: "Request body too large" }, 413);
      }
      body += chunk;
    });
    req.on("end", () => {
      if (bodySize > MAX_BODY_SIZE) return;
      let params = {};
      try { params = body ? JSON.parse(body) : {}; } catch (e) { params = {}; }

      const scraperPath = path.join(__dirname, "..", "scraper", "scraper.py");
      if (!fs.existsSync(scraperPath)) {
        addLog("error", "scrape", "scraper.py not found", { path: scraperPath });
        return sendJSON(res, { error: "Scraper not found" }, 500);
      }

      const pyCmd = process.platform === "win32" ? "python" : "python3";

      // Build CLI arguments from params
      const args = [scraperPath];
      if (params.query)      args.push("--query", params.query);
      if (params.make)       args.push("--make", params.make);
      if (params.model)      args.push("--model", params.model);
      if (params.yearMin)    args.push("--year-min", String(params.yearMin));
      if (params.yearMax)    args.push("--year-max", String(params.yearMax));
      if (params.priceMin)   args.push("--price-min", String(params.priceMin));
      if (params.priceMax)   args.push("--price-max", String(params.priceMax));
      if (params.bodyStyle)  args.push("--body-style", params.bodyStyle);
      if (params.drivetrain) args.push("--drivetrain", params.drivetrain);
      if (params.fuelType)   args.push("--fuel-type", params.fuelType);
      if (params.location)   args.push("--location", params.location);
      if (params.startPage)  args.push("--start-page", String(params.startPage));
      if (params.maxPages)   args.push("--max-pages", String(params.maxPages));
      if (params.limit)      args.push("--limit", String(params.limit));
      if (params.append)     args.push("--append");
      if (params.noImages)   args.push("--no-images");
      if (params.thumbOnly)  args.push("--images-thumb");

      scrapeState.status = "running";
      scrapeState.startedAt = new Date().toISOString();
      scrapeState.finishedAt = null;
      scrapeState.progress = { current: 0, total: 0, phase: "starting" };
      scrapeState.output = [];
      scrapeState.errors = [];
      scrapeState.lastResult = null;
      scrapeState.filters = params;

      const cmdStr = `${pyCmd} ${args.join(" ")}`;
      addLog("info", "scrape", "Scrape started", { command: cmdStr, filters: params });
      sendJSON(res, { message: "Scrape started", status: "running", filters: params });

      const proc = spawn(pyCmd, args, {
        cwd: path.join(__dirname, ".."),
        timeout: 3600000,
      });

      proc.stdout.on("data", (data) => {
        const lines = data.toString().split("\n").filter(Boolean);
        lines.forEach((line) => {
          scrapeState.output.push(line);
          if (scrapeState.output.length > 200) scrapeState.output.shift();
          parseScrapeOutput(line);
          addLog("info", "scrape", line);
        });
      });

      proc.stderr.on("data", (data) => {
        const lines = data.toString().split("\n").filter(Boolean);
        lines.forEach((line) => {
          scrapeState.errors.push(line);
          if (scrapeState.errors.length > 50) scrapeState.errors.shift();
          addLog("warn", "scrape", `STDERR: ${line}`);
        });
      });

      proc.on("close", async (code) => {
        scrapeState.finishedAt = new Date().toISOString();
        if (code === 0) {
          scrapeState.status = "done";
          scrapeState.progress.phase = "done";
          const inv = await loadInventory();
          scrapeState.lastResult = {
            vehicles: inv ? inv.vehicles.length : 0,
            images: inv ? inv.vehicles.reduce((s, v) => s + (v.image_count || 0), 0) : 0,
          };
          addLog("success", "scrape", `Scrape completed successfully`, scrapeState.lastResult);
        } else {
          scrapeState.status = "error";
          addLog("error", "scrape", `Scrape failed with exit code ${code}`);
        }
      });

      proc.on("error", (err) => {
        scrapeState.status = "error";
        scrapeState.finishedAt = new Date().toISOString();
        scrapeState.errors.push(err.message);
        addLog("error", "scrape", `Scrape process error: ${err.message}`);
      });
    }); // end req.on("end")
    return;
  }

  // ──── INVENTORY ────
  if (pathname === "/api/inventory" && req.method === "GET") {
    const data = await loadInventory();
    if (!data) return sendJSON(res, { scraped_at: null, total_vehicles: 0, vehicles: [], message: "No data yet. Run the scraper first." });

    let vehicles = data.vehicles || [];
    let { make, model, year_min, year_max, price_min, price_max, body_style, drivetrain, search, sort, page, per_page } = query;

    // Input sanitization - trim and limit string length
    const sanitizeString = (str) => (str ? String(str).trim().slice(0, 100) : "");
    make = sanitizeString(make);
    model = sanitizeString(model);
    body_style = sanitizeString(body_style);
    drivetrain = sanitizeString(drivetrain);
    search = sanitizeString(search);
    sort = sanitizeString(sort);

    if (search) {
      const q = search.toLowerCase();
      vehicles = vehicles.filter(v =>
        (v.raw_title || "").toLowerCase().includes(q) ||
        (v.make || "").toLowerCase().includes(q) ||
        (v.model || "").toLowerCase().includes(q) ||
        (v.vin || "").toLowerCase().includes(q) ||
        (v.trim || "").toLowerCase().includes(q)
      );
    }
    if (make) vehicles = vehicles.filter(v => (v.make || "").toLowerCase() === make.toLowerCase());
    if (model) vehicles = vehicles.filter(v => (v.model || "").toLowerCase() === model.toLowerCase());
    if (year_min) vehicles = vehicles.filter(v => v.year >= parseInt(year_min));
    if (year_max) vehicles = vehicles.filter(v => v.year <= parseInt(year_max));
    if (price_min) vehicles = vehicles.filter(v => v.price && v.price >= parseInt(price_min));
    if (price_max) vehicles = vehicles.filter(v => v.price && v.price <= parseInt(price_max));
    if (body_style) vehicles = vehicles.filter(v => (v.body_style || "").toLowerCase() === body_style.toLowerCase());
    if (drivetrain) vehicles = vehicles.filter(v => (v.drivetrain || "").toLowerCase() === drivetrain.toLowerCase());

    if (sort === "price_asc") vehicles.sort((a, b) => (a.price || 999999) - (b.price || 999999));
    else if (sort === "price_desc") vehicles.sort((a, b) => (b.price || 0) - (a.price || 0));
    else if (sort === "year_desc") vehicles.sort((a, b) => (b.year || 0) - (a.year || 0));
    else if (sort === "year_asc") vehicles.sort((a, b) => (a.year || 0) - (b.year || 0));
    else if (sort === "mileage_asc") vehicles.sort((a, b) => (a.mileage || 999999) - (b.mileage || 999999));
    else if (sort === "mileage_desc") vehicles.sort((a, b) => (b.mileage || 0) - (a.mileage || 0));

    const pageNum = parseInt(page) || 1;
    const perPage = parseInt(per_page) || 20;
    const totalPages = Math.ceil(vehicles.length / perPage);
    const start = (pageNum - 1) * perPage;

    addLog("debug", "api", `Inventory query`, { search, make, body_style, sort, page: pageNum, results: vehicles.length });

    return sendJSON(res, {
      scraped_at: data.scraped_at,
      total_vehicles: vehicles.length,
      page: pageNum,
      per_page: perPage,
      total_pages: totalPages,
      dealer: data.dealer,
      vehicles: vehicles.slice(start, start + perPage),
    });
  }

  // GET /api/vehicle/:vin
  if (pathname.startsWith("/api/vehicle/") && req.method === "GET") {
    const vin = pathname.split("/api/vehicle/")[1].toUpperCase();
    const data = await loadInventory();
    if (!data) return sendJSON(res, { error: "No inventory data" }, 404);
    const vehicle = data.vehicles.find(v => v.vin === vin);
    if (!vehicle) return sendJSON(res, { error: "Vehicle not found" }, 404);
    return sendJSON(res, vehicle);
  }

  // GET /api/filters
  if (pathname === "/api/filters" && req.method === "GET") {
    const data = await loadInventory();
    if (!data) return sendJSON(res, { makes: [], models: [], years: [], body_styles: [], drivetrains: [] });
    const vehicles = data.vehicles || [];
    const prices = vehicles.map(v => v.price).filter(Boolean);
    return sendJSON(res, {
      makes: [...new Set(vehicles.map(v => v.make).filter(Boolean))].sort(),
      models: [...new Set(vehicles.map(v => v.model).filter(Boolean))].sort(),
      years: [...new Set(vehicles.map(v => v.year).filter(Boolean))].sort((a, b) => b - a),
      body_styles: [...new Set(vehicles.map(v => v.body_style).filter(Boolean))].sort(),
      drivetrains: [...new Set(vehicles.map(v => v.drivetrain).filter(Boolean))].sort(),
      price_range: prices.length ? { min: Math.min(...prices), max: Math.max(...prices) } : { min: 0, max: 0 },
    });
  }

  // GET /api/stats
  if (pathname === "/api/stats" && req.method === "GET") {
    const data = await loadInventory();
    if (!data) return sendJSON(res, { total: 0 });
    const vehicles = data.vehicles || [];
    const prices = vehicles.map(v => v.price).filter(Boolean);
    return sendJSON(res, {
      total: vehicles.length,
      scraped_at: data.scraped_at,
      avg_price: Math.round(prices.reduce((a, b) => a + b, 0) / prices.length) || 0,
      min_price: prices.length ? Math.min(...prices) : 0,
      max_price: prices.length ? Math.max(...prices) : 0,
      total_images: vehicles.reduce((sum, v) => sum + (v.image_count || 0), 0),
      makes_count: new Set(vehicles.map(v => v.make).filter(Boolean)).size,
      top_makes: Object.entries(
        vehicles.reduce((acc, v) => { if (v.make) acc[v.make] = (acc[v.make] || 0) + 1; return acc; }, {})
      ).sort((a, b) => b[1] - a[1]).slice(0, 10).map(([name, count]) => ({ name, count })),
    });
  }

  sendJSON(res, { error: "Not found" }, 404);
}

// ──────── HTTP Server ────────
const server = http.createServer(async (req, res) => {
  try {
    const parsedUrl = new URL(req.url, "http://localhost");
    const pathname = parsedUrl.pathname;
    const query = Object.fromEntries(parsedUrl.searchParams);

    if (req.method === "OPTIONS") {
      res.writeHead(200, {
        "Access-Control-Allow-Origin": ALLOWED_ORIGIN,
        "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, x-api-key",
        ...securityHeaders,
      });
      return res.end();
    }

    if (pathname.startsWith("/api/")) {
      return await handleAPI(req, res, pathname, query);
    }

    // Serve vehicle images with path traversal protection
    if (pathname.startsWith("/images/")) {
      const imgPath = path.join(DATA_DIR, "images", pathname.replace("/images/", ""));
      return serveStatic(res, imgPath, path.join(DATA_DIR, "images"));
    }

    // SPA routing — serve index.html for all non-file paths
    let filePath = path.join(PUBLIC_DIR, pathname === "/" ? "index.html" : pathname);
    if (!fs.existsSync(filePath) || !path.extname(filePath)) {
      filePath = path.join(PUBLIC_DIR, "index.html");
    }
    serveStatic(res, filePath, PUBLIC_DIR);
  } catch (err) {
    res.writeHead(400, { ...securityHeaders });
    res.end("Bad request");
  }
});

server.listen(PORT, () => {
  addLog("success", "server", `Server started on port ${PORT}`);
  console.log(`\n  Automotive Avenues Scraper App`);
  console.log(`  Dashboard:  http://localhost:${PORT}`);
  console.log(`  Inventory:  http://localhost:${PORT}/inventory`);
  console.log(`  Monitor:    http://localhost:${PORT}/monitor`);
  console.log(`  API:        http://localhost:${PORT}/api/inventory`);
  console.log(`  Data dir:   ${DATA_DIR}\n`);
});
