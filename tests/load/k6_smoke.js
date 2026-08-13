import http from "k6/http";
import { check } from "k6";

export const options = {
  scenarios: {
    campus_beta: {
      executor: "constant-arrival-rate",
      rate: 10,
      timeUnit: "1s",
      duration: "10m",
      preAllocatedVUs: 50,
      maxVUs: 50,
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    http_req_duration: ["p(95)<1000"],
    dropped_iterations: ["count==0"],
  },
};

// This is the anonymous read-capacity gate. Destructive/write concurrency is
// covered by tests/test_postgres_release.py against a disposable PostgreSQL DB.

const baseUrl = (__ENV.BASE_URL || "").replace(/\/$/, "");
if (!baseUrl) {
  throw new Error("BASE_URL is required, for example https://forum.example.com");
}

const pages = [
  "/",
  "/?sort=latest",
  "/?tag=" + encodeURIComponent("校园生活"),
  "/?keyword=" + encodeURIComponent("课程") + "&search_scope=all",
  "/health/ready",
];

export default function () {
  const path = pages[Math.floor(Math.random() * pages.length)];
  const response = http.get(baseUrl + path, {
    tags: { page: path },
    timeout: "5s",
  });
  check(response, {
    "response is successful": (res) => res.status >= 200 && res.status < 400,
  });
}
