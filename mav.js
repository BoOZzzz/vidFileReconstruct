const fs = require("fs");
const path = require("path");
const { spawn } = require("child_process");

const puppeteerCore = require("puppeteer");
const puppeteer = require("puppeteer-extra");
const StealthPlugin = require("puppeteer-extra-plugin-stealth");

puppeteer.use(StealthPlugin());

const BASE_URL = "https://missav.ws/en/search/";
const START_HEADERS = {
  Referer: "https://missav.ws/dm265/en",
  "User-Agent":
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0",
};
const EDGE_EXECUTABLE_PATH = "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
const ADBLOCK_EXTENSION_PATH =
  "C:\\Users\\wzeng\\AppData\\Local\\Microsoft\\Edge\\User Data\\Default\\Extensions\\odfafepnkmbhccpbejgmiehpchacaeak\\2026.511.71.0_0";
const FINAL_VISIBLE_CAPTURE_TIMEOUT_MS = 120000;
const MAX_CONCURRENT_PROCESSES = 3;
const BUNDLED_PYTHON_EXECUTABLE_PATH =
  "C:\\Users\\wzeng\\.cache\\codex-runtimes\\codex-primary-runtime\\dependencies\\python\\python.exe";
const PYTHON_EXECUTABLE = process.env.PYTHON || BUNDLED_PYTHON_EXECUTABLE_PATH;
const M3U8_MATCH_TEXT = ".m3u8";
const VIDEO_M3U8_MATCH_TEXT = "video.m3u8";

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function resolveBrowserExecutablePath() {
  const puppeteerPath = puppeteerCore.executablePath();
  if (fs.existsSync(puppeteerPath)) {
    return puppeteerPath;
  }
  if (fs.existsSync(EDGE_EXECUTABLE_PATH)) {
    return EDGE_EXECUTABLE_PATH;
  }
  throw new Error(
    `Browser was not found at the configured executablePath (${puppeteerPath}) and Edge was not found at ${EDGE_EXECUTABLE_PATH}`,
  );
}

function writeResponseFile(responseBody, outputPath) {
  fs.writeFileSync(outputPath, responseBody, "utf8");
}

function writeLinesFile(lines, outputPath) {
  fs.writeFileSync(outputPath, lines.join("\n"), "utf8");
}

function ensureDirectoryExists(directoryPath) {
  fs.mkdirSync(directoryPath, { recursive: true });
}

function sanitizeFileName(value) {
  const sanitized = String(value || "")
    .trim()
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, "_")
    .replace(/\s+/g, "_")
    .replace(/_+/g, "_")
    .replace(/^_+|_+$/g, "");
  return sanitized || "capture";
}

function captureFilePathForPrompt(promptValue) {
  return path.join(path.resolve("input"), `${sanitizeFileName(promptValue)}.txt`);
}

function formatHeaders(headers) {
  const entries = Object.entries(headers || {});
  if (!entries.length) {
    return "none";
  }

  return entries.map(([name, value]) => `${name}: ${value}`).join("\n");
}

function buildFirstUrl(baseUrl, promptValue) {
  if (baseUrl.includes("{prompt}")) {
    return baseUrl.replace("{prompt}", encodeURIComponent(promptValue));
  }
  return new URL(encodeURIComponent(promptValue), baseUrl.replace(/\/?$/, "/")).toString();
}

function readPrompt(question) {
  process.stdout.write(question);
  const buffer = Buffer.alloc(4096);
  const bytesRead = fs.readSync(process.stdin.fd, buffer, 0, buffer.length, null);
  return buffer.toString("utf8", 0, bytesRead).trim();
}

function getArgValue(name) {
  const argIndex = process.argv.indexOf(name);
  if (argIndex < 0 || !process.argv[argIndex + 1]) {
    return null;
  }
  return process.argv[argIndex + 1];
}

function removeArgWithValue(args, name) {
  const argIndex = args.indexOf(name);
  if (argIndex < 0) {
    return args;
  }
  const nextArgs = args.slice();
  nextArgs.splice(argIndex, nextArgs[argIndex + 1] ? 2 : 1);
  return nextArgs;
}

function readPromptFile(filePath) {
  const resolvedPath = path.resolve(filePath);
  const fileContents = fs.readFileSync(resolvedPath, "utf8");
  return fileContents
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function runChildProcess(args) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [__filename, ...args], {
      cwd: process.cwd(),
      stdio: "inherit",
    });

    child.on("close", (code, signal) => {
      resolve({ code, signal });
    });
    child.on("error", (error) => {
      console.log(`Failed to start child process: ${error.message}`);
      resolve({ code: 1, signal: null });
    });
  });
}

function runDownloadProcess(captureFilePath) {
  return new Promise((resolve) => {
    const child = spawn(PYTHON_EXECUTABLE, ["download.py", captureFilePath], {
      cwd: process.cwd(),
      stdio: "inherit",
    });

    child.on("close", (code, signal) => {
      resolve({ code, signal });
    });
    child.on("error", (error) => {
      console.log(`Failed to start download.py: ${error.message}`);
      resolve({ code: 1, signal: null });
    });
  });
}

async function runPromptFile(filePath) {
  const prompts = readPromptFile(filePath);
  if (!prompts.length) {
    console.log(`No prompts found in file: ${path.resolve(filePath)}`);
    return;
  }

  const baseArgs = removeArgWithValue(process.argv.slice(2), "-f");
  const concurrency = Math.min(MAX_CONCURRENT_PROCESSES, prompts.length);
  let nextPromptIndex = 0;
  let failures = 0;
  const captureFilesToDownload = [];

  console.log(`Capturing ${prompts.length} prompt(s) with up to ${concurrency} concurrent process(es).`);

  async function runNextPrompt() {
    while (nextPromptIndex < prompts.length) {
      const index = nextPromptIndex;
      nextPromptIndex += 1;
      const promptValue = prompts[index];

      console.log(`\nStarting process ${index + 1}/${prompts.length}: ${promptValue}`);
      const childArgs = [...removeArgWithValue(baseArgs, "-p"), "-p", promptValue, "--capture-only"];
      const { code, signal } = await runChildProcess(childArgs);
      if (code !== 0 || signal) {
        failures += 1;
        console.log(
          `Process ${index + 1}/${prompts.length} failed${signal ? ` with signal ${signal}` : ` with exit code ${code}`}.`,
        );
        continue;
      }

      const captureFilePath = captureFilePathForPrompt(promptValue);
      if (fs.existsSync(captureFilePath)) {
        captureFilesToDownload.push(captureFilePath);
      } else {
        failures += 1;
        console.log(`Expected capture file was not found: ${captureFilePath}`);
      }
    }
  }

  await Promise.all(Array.from({ length: concurrency }, runNextPrompt));

  console.log(`\nFinished capture phase for ${prompts.length} prompt(s).`);

  if (captureFilesToDownload.length) {
    const downloadFailures = await runDownloadFiles(captureFilesToDownload);
    failures += downloadFailures;
  } else {
    console.log("No capture files were available for download.py.");
  }

  if (failures) {
    process.exitCode = 1;
    console.log(`\nFinished ${prompts.length} prompt(s) with ${failures} failure(s).`);
    return;
  }

  console.log(`\nFinished ${prompts.length} prompt(s).`);
}

async function runDownloadFiles(captureFilePaths) {
  const concurrency = Math.min(MAX_CONCURRENT_PROCESSES, captureFilePaths.length);
  let nextFileIndex = 0;
  let failures = 0;

  console.log(`\nDownloading ${captureFilePaths.length} capture file(s) with up to ${concurrency} concurrent process(es).`);

  async function runNextDownload() {
    while (nextFileIndex < captureFilePaths.length) {
      const index = nextFileIndex;
      nextFileIndex += 1;
      const captureFilePath = captureFilePaths[index];

      console.log(`\nStarting download ${index + 1}/${captureFilePaths.length}: ${captureFilePath}`);
      const { code, signal } = await runDownloadProcess(captureFilePath);
      if (code !== 0 || signal) {
        failures += 1;
        console.log(
          `download.py failed for ${captureFilePath}${signal ? ` with signal ${signal}` : ` with exit code ${code}`}.`,
        );
      }
    }
  }

  await Promise.all(Array.from({ length: concurrency }, runNextDownload));
  return failures;
}

function printCapturedRequests(requests) {
  if (!requests.length) {
    console.log("\nNo full requests containing 'video.m3u8' were captured.");
    return;
  }

  console.log("\nCaptured full requests containing 'video.m3u8':");
  requests.forEach((captured, index) => {
    console.log(`\nRequest ${index + 1}:`);
    console.log(`  URL: ${captured.url}`);
    console.log(`  Method: ${captured.method}`);
    console.log(`  Source: ${captured.source || "unknown"}`);
    console.log(`  Resource type: ${captured.resourceType || "unknown"}`);
    console.log(`  Post data: ${captured.postData || "none"}`);
    console.log("  Headers:");
    Object.entries(captured.headers).forEach(([name, value]) => {
      console.log(`    ${name}: ${value}`);
    });
  });
}

function printM3u8Candidates(urls) {
  if (!urls.length) {
    console.log("\nNo .m3u8 candidate URLs were captured.");
    return;
  }

  console.log("\nCaptured .m3u8 candidate URLs:");
  urls.forEach((url, index) => {
    console.log(`${String(index + 1).padStart(3, "0")}. ${url}`);
  });
}

function printAllRequestUrls(urls) {
  if (!urls.length) {
    console.log("\nNo request URLs were captured.");
    return;
  }

  console.log("\nCaptured request URLs:");
  urls.forEach((url, index) => {
    console.log(`${String(index + 1).padStart(4, "0")}. ${url}`);
  });
}

function printHeaders(label, headers) {
  const entries = Object.entries(headers || {});
  if (!entries.length) {
    console.log(`\n${label}: none`);
    return;
  }

  console.log(`\n${label}:`);
  entries.forEach(([name, value]) => {
    console.log(`  ${name}: ${value}`);
  });
}

function writeVideoM3u8CaptureFile(captures, promptValue, details = {}) {
  const inputDirectory = path.resolve("input");
  ensureDirectoryExists(inputDirectory);

  const outputPath = captureFilePathForPrompt(promptValue);
  const lines = [];

  captures.forEach((captured) => {
    lines.push(
      "REQUEST",
      `URL: ${captured.url}`,
      `Method: ${captured.method || "GET"}`,
      `Source: ${captured.source || "unknown"}`,
      `Resource type: ${captured.resourceType || "unknown"}`,
      `Request ID: ${captured.requestId || "unknown"}`,
      `Post data: ${captured.postData || "none"}`,
      "",
      "Request headers:",
      formatHeaders(captured.headers),
      "",
      "RESPONSE",
      `Status: ${captured.responseStatus || "unknown"} ${captured.responseStatusText || ""}`.trim(),
      `MIME type: ${captured.mimeType || "unknown"}`,
      `Encoded data length: ${captured.encodedDataLength || "unknown"}`,
      `Body base64 encoded by CDP: ${captured.responseBodyBase64Encoded === undefined ? "unknown" : captured.responseBodyBase64Encoded}`,
      "",
      "Response headers:",
      formatHeaders(captured.responseHeaders),
      "",
      "Response body:",
    );

    if (captured.responseBody !== undefined) {
      lines.push(captured.responseBody);
    } else if (captured.responseBodyError) {
      lines.push(`[Unable to read response body: ${captured.responseBodyError}]`);
    } else {
      lines.push("[Response body was not captured before timeout.]");
    }
  });

  fs.writeFileSync(outputPath, lines.join("\n"), "utf8");
  return outputPath;
}

function recordCapturedRequest(capture, requestInfo) {
  const url = requestInfo.url || "";
  if (!url) {
    return;
  }

  const method = requestInfo.method || "GET";
  const headers = { ...(requestInfo.headers || {}) };
  const postData = requestInfo.postData;
  const resourceType = requestInfo.resourceType || "unknown";
  const source = requestInfo.source || "unknown";
  const requestId = requestInfo.requestId;
  const responseStatus = requestInfo.responseStatus;
  const responseStatusText = requestInfo.responseStatusText;
  const responseHeaders = requestInfo.responseHeaders;
  const mimeType = requestInfo.mimeType;

  capture.requestRecords.push({
    url,
    method,
    headers,
    resourceType,
    source,
    requestId,
    responseStatus,
    responseStatusText,
    responseHeaders,
    mimeType,
  });

  if (!capture.seenRequestUrls.has(url)) {
    capture.seenRequestUrls.add(url);
    capture.allRequestUrls.push(url);
  }

  if (url.toLowerCase().includes(M3U8_MATCH_TEXT) && !capture.seenCandidateUrls.has(url)) {
    capture.seenCandidateUrls.add(url);
    capture.m3u8CandidateUrls.push(url);
    console.log(`Captured .m3u8 candidate from ${source}: ${url}`);
  }

  if (!url.toLowerCase().includes(VIDEO_M3U8_MATCH_TEXT)) {
    return null;
  }

  let captured = capture.videoM3u8ByUrl.get(url);
  if (!captured) {
    captured = {
      url,
      method,
      headers,
      postData,
      resourceType,
      source,
    };
    capture.videoM3u8ByUrl.set(url, captured);
    capture.videoM3u8Requests.push(captured);
    capture.seenFullRequestUrls.add(url);
    console.log(`Captured video.m3u8 match from ${source}: ${url}`);
  }

  captured.method = captured.method || method;
  captured.headers = Object.keys(captured.headers || {}).length ? captured.headers : headers;
  captured.postData = captured.postData || postData;
  captured.resourceType = resourceType || captured.resourceType;
  captured.source = source || captured.source;
  captured.requestId = captured.requestId || requestId;
  captured.responseStatus = responseStatus || captured.responseStatus;
  captured.responseStatusText = responseStatusText || captured.responseStatusText;
  captured.responseHeaders = responseHeaders || captured.responseHeaders;
  captured.mimeType = mimeType || captured.mimeType;

  return captured;
}

async function attachNetworkCapture(page) {
  const capture = {
    allRequestUrls: [],
    m3u8CandidateUrls: [],
    videoM3u8Requests: [],
    requestRecords: [],
    seenRequestUrls: new Set(),
    seenCandidateUrls: new Set(),
    seenFullRequestUrls: new Set(),
    videoM3u8ByUrl: new Map(),
    videoM3u8ByRequestId: new Map(),
  };

  page.on("request", (request) => {
    recordCapturedRequest(capture, {
      url: request.url(),
      method: request.method(),
      headers: { ...request.headers() },
      postData: request.postData(),
      resourceType: request.resourceType(),
      source: "puppeteer",
    });
  });

  const cdpSession = await page.target().createCDPSession();
  await cdpSession.send("Network.enable");
  cdpSession.on("Network.requestWillBeSent", (event) => {
    const captured = recordCapturedRequest(capture, {
      requestId: event.requestId,
      url: event.request && event.request.url,
      method: event.request && event.request.method,
      headers: event.request && event.request.headers,
      postData: event.request && event.request.postData,
      resourceType: event.type,
      source: "cdp-request",
    });
    if (captured && event.requestId) {
      capture.videoM3u8ByRequestId.set(event.requestId, captured);
    }
  });
  cdpSession.on("Network.responseReceived", (event) => {
    const captured = recordCapturedRequest(capture, {
      requestId: event.requestId,
      url: event.response && event.response.url,
      method: "GET",
      headers: event.response && event.response.requestHeaders,
      responseStatus: event.response && event.response.status,
      responseStatusText: event.response && event.response.statusText,
      responseHeaders: event.response && event.response.headers,
      mimeType: event.response && event.response.mimeType,
      resourceType: event.type,
      source: "cdp-response",
    });
    if (captured && event.requestId) {
      capture.videoM3u8ByRequestId.set(event.requestId, captured);
    }
  });
  cdpSession.on("Network.loadingFinished", async (event) => {
    const captured = capture.videoM3u8ByRequestId.get(event.requestId);
    if (!captured) {
      return;
    }

    try {
      const responseBody = await cdpSession.send("Network.getResponseBody", {
        requestId: event.requestId,
      });
      captured.responseBody = responseBody.base64Encoded
        ? Buffer.from(responseBody.body, "base64").toString("utf8")
        : responseBody.body;
      captured.responseBodyBase64Encoded = Boolean(responseBody.base64Encoded);
      captured.encodedDataLength = event.encodedDataLength;
      console.log(`Captured response body for video.m3u8: ${captured.url}`);
    } catch (error) {
      captured.responseBodyError = error.message;
      console.log(`Could not capture response body for video.m3u8: ${error.message}`);
    }
  });

  return capture;
}

async function createSession(startHeaders, options = {}) {
  const executablePath = resolveBrowserExecutablePath();
  const headless = options.headless !== false;
  const launchArgs = ["--no-sandbox", "--disable-setuid-sandbox"];
  const hasExtension = Boolean(ADBLOCK_EXTENSION_PATH && fs.existsSync(ADBLOCK_EXTENSION_PATH));
  if (!headless && hasExtension) {
    launchArgs.push(`--disable-extensions-except=${ADBLOCK_EXTENSION_PATH}`);
    launchArgs.push(`--load-extension=${ADBLOCK_EXTENSION_PATH}`);
    console.log(`Loading extension: ${ADBLOCK_EXTENSION_PATH}`);
  } else if (!headless) {
    console.log(`Adblock extension not found at: ${ADBLOCK_EXTENSION_PATH}`);
  }

  const browser = await puppeteer.launch({
    headless,
    executablePath,
    protocolTimeout: 60000,
    defaultViewport: { width: 1366, height: 900 },
    args: launchArgs,
  });

  const page = await browser.newPage();
  const initialHeaders = { ...(startHeaders || {}) };
  const userAgent = initialHeaders["User-Agent"] || initialHeaders["user-agent"];
  delete initialHeaders["User-Agent"];
  delete initialHeaders["user-agent"];

  if (userAgent) {
    await page.setUserAgent(userAgent);
  }
  await page.setExtraHTTPHeaders(initialHeaders);

  const capture = await attachNetworkCapture(page);
  return { browser, page, capture };
}

async function waitForVideoM3u8Capture(capture, timeoutMs = FINAL_VISIBLE_CAPTURE_TIMEOUT_MS, pollMs = 500) {
  const startedAt = Date.now();
  while (Date.now() - startedAt < timeoutMs) {
    const completedCapture = capture.videoM3u8Requests.find(
      (request) => request.responseBody !== undefined || request.responseBodyError,
    );
    if (completedCapture) {
      return {
        foundMatch: true,
        elapsedMs: Date.now() - startedAt,
        captured: completedCapture,
      };
    }

    await sleep(pollMs);
  }

  return {
    foundMatch: capture.videoM3u8Requests.length > 0,
    elapsedMs: Date.now() - startedAt,
    captured: capture.videoM3u8Requests[0] || null,
  };
}

async function main() {
  const filePath = getArgValue("-f");
  if (filePath) {
    await runPromptFile(filePath);
    return;
  }

  const outputPath = getArgValue("--output") || "response.html";
  const requestsOutputPath = getArgValue("--requests-output") || "captured_requests.txt";
  const captureOnly = process.argv.includes("--capture-only");

  if (!BASE_URL) {
    console.log("Set BASE_URL near the top of the file before running this script.");
    return;
  }

  const promptValue = getArgValue("-p") || readPrompt("\nEnter prompt value to append to BASE_URL: ");
  if (!promptValue) {
    console.log("No prompt value provided.");
    return;
  }

  const firstUrl = buildFirstUrl(BASE_URL, promptValue);
  console.log(`\nFirst URL: ${firstUrl}`);
  printHeaders("Start headers", START_HEADERS);

  let visibleBrowser;
  try {
    const visibleSession = await createSession(START_HEADERS, { headless: false });
    visibleBrowser = visibleSession.browser;
    const visiblePage = visibleSession.page;
    const visibleCapture = visibleSession.capture;

    console.log(`Opening first URL in visible browser: ${firstUrl}`);
    await visiblePage.goto(firstUrl, { waitUntil: "domcontentloaded", timeout: 30000 });
    await sleep(1000);
    const visibleFirstPageUrl = visiblePage.url();
    console.log(`Visible browser reached first URL: ${visibleFirstPageUrl}`);

    const finalPageHtml = await visiblePage.content();
    console.log(
      `Click/play the video in the visible browser. Waiting up to ${FINAL_VISIBLE_CAPTURE_TIMEOUT_MS / 1000}s for video.m3u8 traffic...`,
    );

    const { elapsedMs, foundMatch } = await waitForVideoM3u8Capture(visibleCapture);
    if (foundMatch) {
      console.log(`Captured video.m3u8 traffic after: ${elapsedMs}ms`);
    } else {
      console.log(`Timed out after ${elapsedMs}ms without capturing video.m3u8 traffic`);
    }

    await visibleBrowser.close();
    visibleBrowser = null;
    console.log("Closed visible browser.");

    const capturedResponsePath = writeVideoM3u8CaptureFile(visibleCapture.videoM3u8Requests, promptValue, {
      firstUrl,
      pageUrl: visibleFirstPageUrl,
    });
    console.log(`Saved video.m3u8 request/response capture to: ${capturedResponsePath}`);

    if (visibleCapture.videoM3u8Requests.length && !captureOnly) {
      console.log(`Running download.py for: ${capturedResponsePath}`);
      const { code, signal } = await runDownloadProcess(capturedResponsePath);
      if (code !== 0 || signal) {
        process.exitCode = 1;
        console.log(
          `download.py failed for ${capturedResponsePath}${signal ? ` with signal ${signal}` : ` with exit code ${code}`}.`,
        );
      }
    } else if (!visibleCapture.videoM3u8Requests.length) {
      process.exitCode = 1;
      console.log("Skipping download.py because no video.m3u8 request was captured.");
    } else {
      console.log("Skipping download.py until batch capture phase is complete.");
    }

    writeResponseFile(finalPageHtml, path.resolve(outputPath));
    console.log(`\nSaved response body to: ${path.resolve(outputPath)}`);

    writeLinesFile(visibleCapture.allRequestUrls, path.resolve(requestsOutputPath));
    console.log(`Saved captured request URLs to: ${path.resolve(requestsOutputPath)}`);

    printAllRequestUrls(visibleCapture.allRequestUrls);
    printM3u8Candidates(visibleCapture.m3u8CandidateUrls);
    printCapturedRequests(visibleCapture.videoM3u8Requests);
  } catch (error) {
    process.exitCode = 1;
    console.log(`Request failed: ${error.message}`);
  } finally {
    if (visibleBrowser) {
      await visibleBrowser.close();
    }
  }
}

main();
