export async function openStudioSection(page, name) {
  const nav = page.getByRole("navigation", { name: "配置章节" });
  const select = page.getByRole("combobox", { name: "配置章节" });
  await nav.or(select).waitFor();
  if (await nav.isVisible()) {
    await nav.getByRole("button", { name, exact: true }).click();
  } else {
    await page.locator(".studio-section-select").click();
    await page.locator(".ant-select-dropdown:visible").getByText(name, { exact: true }).click();
  }
  await page.getByRole("heading", { name, exact: true }).waitFor();
}
