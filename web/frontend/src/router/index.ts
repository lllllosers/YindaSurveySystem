import { createRouter, createWebHistory } from "vue-router";

import MainLayout from "../layouts/MainLayout.vue";
import { useAuthStore } from "../stores/auth";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: "/login",
      name: "login",
      component: () => import("../views/LoginView.vue"),
      meta: { public: true },
    },
    {
      path: "/",
      component: MainLayout,
      children: [
        {
          path: "",
          name: "dashboard",
          component: () => import("../views/DashboardView.vue"),
        },
        { path: "profile", component: () => import("../views/ProfileView.vue") },
        {
          path: "projects",
          name: "projects",
          component: () => import("../views/ProjectsView.vue"),
          meta: { permission: "projects.read" },
        },
        {
          path: "teams",
          component: () => import("../views/BusinessPeopleView.vue"),
          props: { team: true },
          meta: { permission: "business.team" },
        },
        {
          path: "people",
          component: () => import("../views/BusinessPeopleView.vue"),
          meta: { permission: "business.people" },
        },
        {
          path: "master-data",
          name: "master-data",
          component: () => import("../views/MasterDataView.vue"),
          meta: { permission: "master_data.read" },
        },
        {
          path: "tasks",
          name: "tasks",
          component: () => import("../views/TasksView.vue"),
          meta: { permission: "tasks.read" },
        },
        {
          path: "online-entry",
          name: "online-entry",
          component: () => import("../views/OnlineEntryView.vue"),
          meta: { permission: "online_entries.read" },
        },
        {
          path: "online-reviews",
          name: "online-reviews",
          component: () => import("../views/OnlineReviewView.vue"),
          meta: { permission: "online_entries.review" },
        },
        {
          path: "results",
          name: "results",
          component: () => import("../views/ResultsView.vue"),
          meta: { permission: "results.read" },
        },
        {
          path: "results/:submissionUid",
          name: "result-detail",
          component: () => import("../views/ResultDetailView.vue"),
          meta: { permission: "results.read" },
        },
        {
          path: "engineering-ledger",
          component: () => import("../views/EngineeringLedgerView.vue"),
          meta: { permission: "central_records.read" },
        },
        {
          path: "delivery",
          component: () => import("../views/DeliveryView.vue"),
          meta: { permission: "projects.read" },
        },
        {
          path: "central-records",
          name: "central-records",
          component: () => import("../views/CentralRecordsView.vue"),
          meta: { permission: "central_records.read" },
        },
        {
          path: "users",
          name: "users",
          component: () => import("../views/UsersView.vue"),
          meta: { adminOnly: true },
        },
        {
          path: "audit",
          name: "audit",
          component: () => import("../views/AuditView.vue"),
          meta: { permission: "audit.read" },
        },
        {
          path: ":pathMatch(.*)*",
          name: "not-found",
          component: () => import("../views/NotFoundView.vue"),
        },
      ],
    },
  ],
});

router.beforeEach(async (to) => {
  const auth = useAuthStore();

  if (!auth.initialized) {
    await auth.bootstrap();
  }

  if (to.meta.public) {
    if (to.name === "login" && auth.isAuthenticated) {
      return { name: "dashboard" };
    }
    return true;
  }

  if (!auth.isAuthenticated) {
    return {
      name: "login",
      query: { redirect: to.fullPath },
    };
  }

  if (to.meta.adminOnly && !auth.isAdmin) {
    return { name: "dashboard" };
  }

  if (
    typeof to.meta.permission === "string" &&
    !auth.hasPermission(to.meta.permission)
  ) {
    return { name: "dashboard" };
  }

  return true;
});
