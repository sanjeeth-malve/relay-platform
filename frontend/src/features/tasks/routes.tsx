import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { TaskDetailPage } from "./TaskDetailPage";
import { TasksListPage } from "./TasksListPage";

export const featureNav: FeatureNavEntry = {
  id: "tasks",
  label: "Tasks",
  path: "/tasks",
  group: "workspace",
  order: 3,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  { path: "/tasks", element: <TasksListPage /> },
  { path: "/tasks/:taskId", element: <TaskDetailPage /> },
];
