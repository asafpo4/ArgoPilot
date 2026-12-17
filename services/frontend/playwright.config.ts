import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

// The UI tests run the whole stack on 127.0.0.1, on ports of their own, so a stack the developer
// already runs on 3000 and 8000-8002 is never used or disturbed. Nothing leaves the machine:
// weather-service asks a fake Open-Meteo, and registry-service has no S3 bucket or AWS settings.
const HOST = "127.0.0.1";
const PORTS = { frontend: 3100, registry: 8100, weather: 8101, planner: 8102, openMeteo: 8199 };
const url = (port: number) => `http://${HOST}:${port}`;

const SERVICES = path.resolve(__dirname, "..");
const SUPPORT = path.resolve(__dirname, "tests/support");
// A fresh seed on every run, in a folder git ignores: never the developer's registry.db.
const REGISTRY_DB = path.resolve(__dirname, ".e2e/registry.db");

// Each service reads the .env in its own folder; serve_service.py loads the settings without it.
const serve = (service: string, port: number) =>
  `uv run --directory ${path.join(SERVICES, `${service}-service`)} python ${path.join(SUPPORT, "serve_service.py")} ${service} ${port}`;

// uv must use each service's own environment, not one the developer's shell has activated.
const PYTHON_ENV = { VIRTUAL_ENV: "" };

export default defineConfig({
  testDir: "./tests",
  testMatch: "**/*.spec.ts",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: url(PORTS.frontend),
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      name: "open-meteo (fake)",
      command: `python3 ${path.join(SUPPORT, "fake_open_meteo.py")} ${PORTS.openMeteo}`,
      url: `${url(PORTS.openMeteo)}/health`,
      reuseExistingServer: false,
    },
    {
      name: "registry",
      command: `mkdir -p ${path.dirname(REGISTRY_DB)} && bash ${path.join(SERVICES, "registry-service/seed_registry.sh")} ${REGISTRY_DB} && ${serve("registry", PORTS.registry)}`,
      url: `${url(PORTS.registry)}/health`,
      env: { ...PYTHON_ENV, DATABASE_URL: `sqlite:///${REGISTRY_DB}` },
      reuseExistingServer: false,
    },
    {
      name: "weather",
      command: serve("weather", PORTS.weather),
      url: `${url(PORTS.weather)}/health`,
      env: { ...PYTHON_ENV, PROVIDER_BASE_URL: `${url(PORTS.openMeteo)}/v1/forecast` },
      reuseExistingServer: false,
    },
    {
      name: "planner",
      command: serve("planner", PORTS.planner),
      url: `${url(PORTS.planner)}/health`,
      env: {
        ...PYTHON_ENV,
        REGISTRY_BASE_URL: url(PORTS.registry),
        WEATHER_BASE_URL: url(PORTS.weather),
      },
      reuseExistingServer: false,
    },
    {
      // Built and started the way production runs it. process.env wins over any .env* file.
      name: "frontend",
      command: `npm run build && npm run start -- -H ${HOST} -p ${PORTS.frontend}`,
      url: url(PORTS.frontend),
      env: {
        REGISTRY_URL: url(PORTS.registry),
        WEATHER_URL: url(PORTS.weather),
        PLANNER_URL: url(PORTS.planner),
        NEXT_TELEMETRY_DISABLED: "1",
      },
      timeout: 240_000,
      reuseExistingServer: false,
    },
  ],
});
