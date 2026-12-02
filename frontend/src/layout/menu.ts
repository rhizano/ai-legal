/** Left side-panel navigation, grouped into sections (Sakai style). */

export interface MenuItem {
  label: string;
  icon: string;
  to: string;
}

export interface MenuSection {
  title: string;
  items: MenuItem[];
}

export const menuSections: MenuSection[] = [
  {
    title: "Overview",
    items: [
      { label: "Home", icon: "pi pi-home", to: "/" },
      { label: "Dashboard", icon: "pi pi-chart-bar", to: "/dashboard" },
    ],
  },
  {
    title: "Contracts",
    items: [
      { label: "Upload", icon: "pi pi-upload", to: "/upload" },
      // "Compare" is hidden for now; its route remains so it can be restored.
      { label: "Review", icon: "pi pi-inbox", to: "/review-documents" },
      { label: "Approved", icon: "pi pi-verified", to: "/approved-documents" },
    ],
  },
  {
    title: "Knowledge",
    items: [
      { label: "Repository", icon: "pi pi-book", to: "/knowledge" },
      // "Precedents" is hidden for now; its route remains so it can be restored.
      { label: "Ingestion", icon: "pi pi-database", to: "/ingestion" },
    ],
  },
  {
    title: "System",
    items: [{ label: "Configuration", icon: "pi pi-cog", to: "/config" }],
  },
];
