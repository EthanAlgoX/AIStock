import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, it, vi } from "vitest";

import { workspaceRunFixture, workspaceTaskFixture } from "../../testWorkspaceFixtures";
import TaskRunDetailPage from "../TaskRunDetailPage";

const api = vi.hoisted(() => ({ getRun: vi.fn(), createTask: vi.fn(), runTask: vi.fn() }));
vi.mock("../../api/workspace", () => ({ workspaceApi: api }));

it("discloses method updates and creates a new task without replaying a stale snapshot", async () => {
  const task = workspaceTaskFixture({ config: { strategyVersionId: 20, methodSnapshot: { skills: [{ version: 1 }] } } });
  const run = workspaceRunFixture(task, { id: "old" });
  api.getRun.mockResolvedValue(run);
  api.createTask.mockResolvedValue({ id: "new-task" });
  api.runTask.mockResolvedValue({ id: "new-run" });
  render(<MemoryRouter initialEntries={["/runs/old"]}>
    <Routes>
      <Route path="/runs/:runId" element={<TaskRunDetailPage />} />
      <Route path="/runs/new-run" element={<p>新的运行</p>} />
    </Routes>
  </MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: /使用最新可用的方法版本重新运行（产生新消耗）/ }));
  expect(api.getRun).toHaveBeenCalledWith("old");
  await waitFor(() => expect(api.runTask).toHaveBeenCalledWith("new-task"));
  expect(api.createTask).toHaveBeenCalledWith(expect.objectContaining({
    config: { strategyVersionId: 20 }, capabilities: task.capabilities,
  }));
  expect(task.config.methodSnapshot).toBeDefined();
  expect(await screen.findByText("新的运行")).toBeVisible();
});
