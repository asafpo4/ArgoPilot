import { expect, test } from "@playwright/test";

// North block's id in the seed (services/registry-service/sql/seed_data.sql).
const NORTH_BLOCK_ID = "c8f3d1b0-4d2e-5a1b-8b22-1d6e3f702002";

// The grower's path: the list of plots, then one plot and today's recommendation.
// The whole stack runs locally (see playwright.config.ts), with a fake Open-Meteo and no AWS.
test("a grower opens North block and sees today's recommendation", async ({ page }) => {
  await page.goto("/");

  // The link's name is the plot name followed by its crop and area.
  await page.getByRole("link", { name: /^North block\b/ }).click();

  await expect(page).toHaveURL(`/plots/${NORTH_BLOCK_ID}`);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Southern block (must fail)");
  await expect(
    page.getByRole("heading", { name: /^(Water for\s*\d+ minutes?|No irrigation today)$/ }),
  ).toBeVisible();
});
