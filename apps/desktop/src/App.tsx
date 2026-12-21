import { useCallback, useMemo, useState } from "react";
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

export interface SelectedUnit {
  bookId: string;
  slug: string;
}

export interface AppProps {
  api?: TauriApi;
}

const ROUTE_ITEMS: { id: StudioRoute; label: string; description: string }[] = [
  {
    id: "dashboard",
    label: "Dashboard",
    description: "Quản lý đa đầu sách, trạng thái chương, trình theo dõi thư mục và cầu nối Antigravity.",
  },
  {
    id: "wizard",
    label: "Wizard PDF",
    description: "Khảo sát PDF vector/ảnh ghép, gán vai trò trực quan và tạo book_profile.json.",
  },
  {
    id: "glossary",
    label: "Glossary",
    description: "Quản trị từ điển 3 tầng (Global / US-UK / Book), duyệt xung đột, thử QA Lớp 1 và xuất bản có sao lưu .bak.",
  },
  {
    id: "migration",
    label: "Di trú",
    description: "Di trú 7 đầu sách gốc sang Book IR v1 không dịch lại, đối chiếu Golden Parity Audit và cắt chuyển an toàn có hoàn tác.",
  },
  {
    id: "tier1",
    label: "Tier-1 Editor",
    description: "Chỉnh sửa hình Việt hóa Tầng 1 chế độ kép (pdf_vector & raster_png) xuất 300 DPI sRGB.",
  },
  {
    id: "workbench",
    label: "QA Workbench",
    description: "Bàn làm việc 3 khung đối chiếu PDF gốc – bản dịch, kiểm định Lớp 1 và dựng lại trực tiếp.",
  },
];

export function App({ api }: AppProps) {
  const studioApi = useMemo(() => api ?? createTauriApi(), [api]);
  const [route, setRoute] = useState<StudioRoute>("dashboard");
  const [selectedUnit, setSelectedUnit] = useState<SelectedUnit | null>(null);
  const [preferredBookId, setPreferredBookId] = useState<string | null>(null);

  const activeRouteMeta = ROUTE_ITEMS.find((item) => item.id === route) ?? ROUTE_ITEMS[0];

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

  return (
    <div className="studio-shell" data-api-ready={Boolean(studioApi)}>
      <header className="studio-header">
        <div className="studio-brand">
          <span className="studio-brand-mark" aria-hidden="true">
            +
          </span>
          <div>
            <h1 className="studio-title">MedBook Studio</h1>
            <p className="studio-subtitle">Hệ thống xuất bản sách Y khoa song ngữ (Tauri v2)</p>
          </div>
        </div>

        <nav className="studio-nav" aria-label="Điều hướng chính">
          {ROUTE_ITEMS.map((item) => {
            const isActive = route === item.id;
            return (
              <button
                key={item.id}
                type="button"
                className={`studio-nav-btn${isActive ? " is-active" : ""}`}
                aria-current={isActive ? "page" : undefined}
                onClick={() => setRoute(item.id)}
              >
                {item.label}
              </button>
            );
          })}
        </nav>
      </header>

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
  );
}

export default App;
