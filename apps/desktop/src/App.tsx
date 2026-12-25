import { useCallback, useEffect, useMemo, useState } from "react";
import { CommandPalette, type CommandPaletteItem } from "./components/CommandPalette";
import { createTauriApi } from "./lib/tauriApi";
import { DashboardScreen } from "./screens/DashboardScreen";
import { GlossaryScreen } from "./screens/GlossaryScreen";
import { MigrationScreen } from "./screens/MigrationScreen";
import { PdfWizardScreen } from "./screens/PdfWizardScreen";
import { Tier1EditorScreen } from "./screens/Tier1EditorScreen";
import { WorkbenchScreen } from "./screens/WorkbenchScreen";
import type { TauriApi } from "./types/contracts";

export type StudioRoute =
  | "dashboard"
  | "wizard"
  | "glossary"
  | "migration"
  | "tier1"
  | "workbench";

export type StudioVisualStyle = "liquid-glass" | "swiss-style";

export interface SelectedUnit {
  bookId: string;
  slug: string;
}

export interface AppProps {
  api?: TauriApi;
}

const STYLE_STORAGE_KEY = "medbook.ui.style";

function readInitialVisualStyle(): StudioVisualStyle {
  try {
    const saved = window.localStorage.getItem(STYLE_STORAGE_KEY);
    if (saved === "liquid-glass" || saved === "swiss-style") {
      return saved;
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
  return "liquid-glass";
}

interface RouteMeta {
  id: StudioRoute;
  label: string;
  group: "editorial" | "governance";
  description: string;
}

const ROUTE_ITEMS: RouteMeta[] = [
  {
    id: "dashboard",
    label: "Dashboard",
    group: "editorial",
    description: "Quản lý đa đầu sách, trạng thái chương, trình theo dõi thư mục và cầu nối Antigravity.",
  },
  {
    id: "workbench",
    label: "QA Workbench",
    group: "editorial",
    description: "Bàn làm việc 3 khung đối chiếu PDF gốc – bản dịch, kiểm định Lớp 1 và dựng lại trực tiếp.",
  },
  {
    id: "tier1",
    label: "Tier-1 Editor",
    group: "editorial",
    description: "Chỉnh sửa hình Việt hóa Tầng 1 chế độ kép (pdf_vector & raster_png) xuất 300 DPI sRGB.",
  },
  {
    id: "wizard",
    label: "Wizard PDF",
    group: "governance",
    description: "Khảo sát PDF vector/ảnh ghép, gán vai trò trực quan và tạo book_profile.json.",
  },
  {
    id: "glossary",
    label: "Glossary",
    group: "governance",
    description: "Quản trị từ điển 3 tầng (Global / US-UK / Book), duyệt xung đột, thử QA Lớp 1 và xuất bản có sao lưu .bak.",
  },
  {
    id: "migration",
    label: "Di trú",
    group: "governance",
    description: "Di trú 7 đầu sách gốc sang Book IR v1 không dịch lại, đối chiếu Golden Parity Audit và cắt chuyển an toàn có hoàn tác.",
  },
];

function RouteIcon({ route }: { route: StudioRoute }) {
  switch (route) {
    case "dashboard":
      return (
        <svg className="studio-ico" viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="3" width="7" height="9" rx="1" />
          <rect x="14" y="3" width="7" height="5" rx="1" />
          <rect x="14" y="12" width="7" height="9" rx="1" />
          <rect x="3" y="16" width="7" height="5" rx="1" />
        </svg>
      );
    case "workbench":
      return (
        <svg className="studio-ico" viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <line x1="9" y1="4" x2="9" y2="20" />
          <line x1="15" y1="4" x2="15" y2="20" />
        </svg>
      );
    case "tier1":
      return (
        <svg className="studio-ico" viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="3" width="18" height="18" rx="2" />
          <circle cx="8.5" cy="8.5" r="1.5" />
          <path d="M21 15l-5-5L5 21" />
        </svg>
      );
    case "wizard":
      return (
        <svg className="studio-ico" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
          <polyline points="14 2 14 8 20 8" />
        </svg>
      );
    case "glossary":
      return (
        <svg className="studio-ico" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
          <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
        </svg>
      );
    case "migration":
      return (
        <svg className="studio-ico" viewBox="0 0 24 24" aria-hidden="true">
          <polyline points="16 3 21 3 21 8" />
          <line x1="4" y1="20" x2="21" y2="3" />
        </svg>
      );
  }
}

export function App({ api }: AppProps) {
  const studioApi = useMemo(() => api ?? createTauriApi(), [api]);
  const [route, setRoute] = useState<StudioRoute>("dashboard");
  const [selectedUnit, setSelectedUnit] = useState<SelectedUnit | null>(null);
  const [preferredBookId, setPreferredBookId] = useState<string | null>(null);
  const [visualStyle, setVisualStyle] = useState<StudioVisualStyle>(readInitialVisualStyle);
  const [navCollapsed, setNavCollapsed] = useState<boolean>(false);
  const [cmdOpen, setCmdOpen] = useState<boolean>(false);

  const activeRouteMeta = ROUTE_ITEMS.find((item) => item.id === route) ?? ROUTE_ITEMS[0];
  const editorialRoutes = useMemo(
    () => ROUTE_ITEMS.filter((item) => item.group === "editorial"),
    []
  );
  const governanceRoutes = useMemo(
    () => ROUTE_ITEMS.filter((item) => item.group === "governance"),
    []
  );

  const handleSetVisualStyle = useCallback((next: StudioVisualStyle) => {
    setVisualStyle(next);
    try {
      window.localStorage.setItem(STYLE_STORAGE_KEY, next);
    } catch {
      // Ignore persistence errors
    }
  }, []);

  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        setCmdOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const handleOpenWizard = useCallback(() => {
    setRoute("wizard");
  }, []);

  const handleOpenMigration = useCallback(() => {
    setRoute("migration");
  }, []);

  const handleProfileSaved = useCallback((bookId: string) => {
    setPreferredBookId(bookId);
    setRoute("dashboard");
  }, []);

  const handleOpenWorkbench = useCallback((bookId: string, slug: string) => {
    setPreferredBookId(bookId);
    setSelectedUnit({ bookId, slug });
    setRoute("workbench");
  }, []);

  const handleOpenTier1 = useCallback((bookId: string, slug: string) => {
    setPreferredBookId(bookId);
    setSelectedUnit({ bookId, slug });
    setRoute("tier1");
  }, []);

  const handleBackToDashboard = useCallback(() => {
    setRoute("dashboard");
  }, []);

  const commandItems = useMemo<CommandPaletteItem[]>(
    () => [
      {
        id: "style-liquid-glass",
        label: "Đổi giao diện: Liquid Glass",
        hint: "Giao diện",
        keywords: "liquid glass theme style",
        onSelect: () => handleSetVisualStyle("liquid-glass"),
      },
      {
        id: "style-swiss-grid",
        label: "Đổi giao diện: Swiss Grid",
        hint: "Giao diện",
        keywords: "swiss grid minimal theme style",
        onSelect: () => handleSetVisualStyle("swiss-style"),
      },
      ...ROUTE_ITEMS.map((item) => ({
        id: `route-${item.id}`,
        label: `Mở ${item.label}`,
        hint: item.group === "editorial" ? "Biên tập" : "Quản trị",
        keywords: item.description,
        onSelect: () => setRoute(item.id),
      })),
    ],
    [handleSetVisualStyle]
  );

  const renderNavButton = (item: RouteMeta) => {
    const isActive = route === item.id;
    return (
      <button
        key={item.id}
        type="button"
        className={`studio-nav-btn${isActive ? " is-active" : ""}`}
        aria-current={isActive ? "page" : undefined}
        onClick={() => setRoute(item.id)}
      >
        <span className="studio-nav-icon" aria-hidden="true">
          <RouteIcon route={item.id} />
        </span>
        <span className="studio-nav-label">{item.label}</span>
      </button>
    );
  };

  return (
    <div
      className="studio-shell"
      data-api-ready={Boolean(studioApi)}
      data-qstyle={visualStyle}
    >
      <header className="studio-header">
        <div className="studio-header-left">
          <button
            type="button"
            className="studio-icon-btn"
            aria-label="Ẩn hoặc hiện thanh điều hướng"
            aria-expanded={!navCollapsed}
            onClick={() => setNavCollapsed((prev) => !prev)}
          >
            <svg className="studio-ico" viewBox="0 0 24 24" aria-hidden="true">
              <rect x="3" y="4" width="18" height="16" rx="2" />
              <line x1="9" y1="4" x2="9" y2="20" />
            </svg>
          </button>

          <div className="studio-brand">
            <span className="studio-brand-mark" aria-hidden="true">
              <svg className="studio-ico" viewBox="0 0 24 24">
                <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
                <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
                <line x1="10" y1="8" x2="16" y2="8" />
                <line x1="10" y1="12" x2="14" y2="12" />
              </svg>
            </span>
            <div className="studio-brand-text">
              <h1 className="studio-title">MedBook Studio</h1>
              <p className="studio-subtitle">
                Xuất bản sách Y khoa song ngữ · ĐHYK Phạm Ngọc Thạch
              </p>
            </div>
          </div>
        </div>

        <div
          className="studio-style-switcher"
          role="radiogroup"
          aria-label="Chọn giao diện hiển thị"
        >
          <button
            type="button"
            role="radio"
            aria-checked={visualStyle === "liquid-glass"}
            className={`studio-style-btn${visualStyle === "liquid-glass" ? " is-active" : ""}`}
            onClick={() => handleSetVisualStyle("liquid-glass")}
          >
            Liquid Glass
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={visualStyle === "swiss-style"}
            className={`studio-style-btn${visualStyle === "swiss-style" ? " is-active" : ""}`}
            onClick={() => handleSetVisualStyle("swiss-style")}
          >
            Swiss Grid
          </button>
        </div>

        <div className="studio-header-right">
          <button
            type="button"
            className="studio-cmd-trigger"
            onClick={() => setCmdOpen(true)}
          >
            <svg className="studio-ico" viewBox="0 0 24 24" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <line x1="21" y1="21" x2="16.65" y2="16.65" />
            </svg>
            <span className="studio-cmd-label">Tìm nhanh</span>
            <span className="studio-keycap-pair" aria-hidden="true">
              <kbd className="studio-keycap">Ctrl</kbd>
              <kbd className="studio-keycap">K</kbd>
            </span>
          </button>
        </div>
      </header>

      <div className="studio-workspace">
        {!navCollapsed && (
          <aside className="studio-nav-rail" aria-label="Điều hướng ứng dụng">
            <nav className="studio-nav" aria-label="Điều hướng chính">
              <div className="studio-nav-group">
                <div className="studio-nav-group-label">Biên tập &amp; Xuất bản</div>
                <div className="studio-nav-list">
                  {editorialRoutes.map(renderNavButton)}
                </div>
              </div>

              <div className="studio-nav-group">
                <div className="studio-nav-group-label">Quản trị &amp; Di trú</div>
                <div className="studio-nav-list">
                  {governanceRoutes.map(renderNavButton)}
                </div>
              </div>
            </nav>

            <div className="studio-rail-footer">
              {selectedUnit ? (
                <div className="studio-rail-unit">
                  <span className="studio-rail-meta-label">Đang mở</span>
                  <code className="studio-rail-unit-code">
                    {selectedUnit.bookId}/{selectedUnit.slug}
                  </code>
                </div>
              ) : (
                <div className="studio-rail-unit">
                  <span className="studio-rail-meta-label">Phiên làm việc</span>
                  <span className="studio-rail-status">
                    <span className="studio-status-dot" aria-hidden="true" />
                    Sẵn sàng cục bộ
                  </span>
                </div>
              )}
            </div>
          </aside>
        )}

        <main className="studio-main">
          {route === "dashboard" ? (
            <DashboardScreen
              api={studioApi}
              onOpenWorkbench={handleOpenWorkbench}
              onOpenTier1={handleOpenTier1}
              onOpenWizard={handleOpenWizard}
              onOpenMigration={handleOpenMigration}
              initialSelectedBookId={preferredBookId}
            />
          ) : route === "wizard" ? (
            <PdfWizardScreen
              api={studioApi}
              onProfileSaved={handleProfileSaved}
              onOpenWorkbench={handleOpenWorkbench}
              onBack={handleBackToDashboard}
            />
          ) : route === "glossary" ? (
            <GlossaryScreen api={studioApi} onBack={handleBackToDashboard} />
          ) : route === "migration" ? (
            <MigrationScreen api={studioApi} onBack={handleBackToDashboard} />
          ) : route === "tier1" ? (
            selectedUnit ? (
              <Tier1EditorScreen
                api={studioApi}
                bookId={selectedUnit.bookId}
                slug={selectedUnit.slug}
                onBack={handleBackToDashboard}
              />
            ) : (
              <section className="studio-placeholder-card">
                <div className="studio-placeholder-header">
                  <h2>{activeRouteMeta.label}</h2>
                </div>
                <p className="studio-placeholder-desc">
                  Chưa chọn chương để chỉnh sửa hình Tầng 1. Hãy chọn một chương từ Dashboard và
                  nhấn <strong>Hình T1</strong>.
                </p>
                <div className="studio-placeholder-meta">
                  <button
                    type="button"
                    className="btn-primary"
                    onClick={handleBackToDashboard}
                  >
                    Quay lại Dashboard
                  </button>
                </div>
              </section>
            )
          ) : selectedUnit ? (
            <WorkbenchScreen
              api={studioApi}
              bookId={selectedUnit.bookId}
              slug={selectedUnit.slug}
              onBack={handleBackToDashboard}
              onOpenTier1={handleOpenTier1}
            />
          ) : (
            <section className="studio-placeholder-card">
              <div className="studio-placeholder-header">
                <h2>{activeRouteMeta.label}</h2>
              </div>
              <p className="studio-placeholder-desc">
                Chưa chọn chương để đối chiếu và kiểm định QA. Hãy chọn một chương từ Dashboard và
                nhấn <strong>Soi &amp; Sửa</strong>.
              </p>
              <div className="studio-placeholder-meta">
                <button
                  type="button"
                  className="btn-primary"
                  onClick={handleBackToDashboard}
                >
                  Quay lại Dashboard
                </button>
              </div>
            </section>
          )}
        </main>
      </div>

      <CommandPalette
        open={cmdOpen}
        items={commandItems}
        onClose={() => setCmdOpen(false)}
      />
    </div>
  );
}

export default App;
