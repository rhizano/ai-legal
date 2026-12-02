import { createRouter, createWebHistory, type RouteRecordRaw } from "vue-router";

const routes: RouteRecordRaw[] = [
  {
    path: "/",
    name: "home",
    component: () => import("./views/HomeView.vue"),
    meta: { title: "Home" },
  },
  {
    path: "/upload",
    name: "upload",
    component: () => import("./views/UploadView.vue"),
    meta: { title: "Upload" },
  },
  {
    path: "/compare",
    name: "compare",
    component: () => import("./views/CompareView.vue"),
    meta: { title: "Compare" },
  },
  {
    path: "/dashboard",
    name: "dashboard",
    component: () => import("./views/DashboardView.vue"),
    meta: { title: "Dashboard" },
  },
  {
    path: "/knowledge",
    name: "knowledge",
    component: () => import("./views/KnowledgeView.vue"),
    meta: { title: "Repository" },
  },
  {
    path: "/precedents",
    name: "precedents",
    component: () => import("./views/PrecedentsView.vue"),
    meta: { title: "Precedents" },
  },
  {
    path: "/ingestion",
    name: "ingestion",
    component: () => import("./views/IngestionView.vue"),
    meta: { title: "Ingestion" },
  },
  {
    path: "/approved-documents",
    name: "approved-documents",
    component: () => import("./views/ApprovedDocumentsView.vue"),
    meta: { title: "Approved Documents" },
  },
  {
    path: "/config",
    name: "config",
    component: () => import("./views/ConfigView.vue"),
    meta: { title: "Configuration" },
  },
  {
    path: "/contracts/:id",
    name: "contract-detail",
    component: () => import("./views/ContractDetailView.vue"),
    meta: { title: "Contract_Document" },
  },
  {
    path: "/contracts/:id/review",
    name: "contract-review",
    component: () => import("./views/ContractReviewView.vue"),
    meta: { title: "Review" },
  },
  {
    path: "/contracts/:id/approval",
    name: "contract-approval",
    component: () => import("./views/ContractApprovalView.vue"),
    meta: { title: "Approval Summary" },
  },
  {
    path: "/review-documents",
    name: "review-documents",
    component: () => import("./views/ReviewDocumentsView.vue"),
    meta: { title: "Review Documents" },
  },
  {
    path: "/:pathMatch(.*)*",
    redirect: "/",
  },
];

export const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior() {
    return { top: 0 };
  },
});

router.afterEach((to) => {
  const title = (to.meta?.title as string) ?? "";
  document.title = title
    ? `${title} · Legal Review`
    : "Legal Document Review & Compliance Checker";
});
