import { lazy, Suspense } from "react";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "./auth/AuthContext";

const App = lazy(() => import("./App"));
const ChatPage = lazy(() => import("./routes/ChatPage"));
const DocumentPage = lazy(() => import("./routes/DocumentPage"));
const DocumentsPage = lazy(() => import("./routes/DocumentsPage"));
const LoginPage = lazy(() => import("./routes/LoginPage"));
const NotFoundPage = lazy(() => import("./routes/NotFoundPage"));

function PageFallback() {
  return (
    <main aria-busy="true" className="p-8" role="status">
      Loading Atlas…
    </main>
  );
}

function RequireAuth() {
  const { token } = useAuth();
  const location = useLocation();

  return token ? (
    <Outlet />
  ) : (
    <Navigate to="/login" replace state={{ from: location }} />
  );
}

export function AppRoutes() {
  return (
    <Suspense fallback={<PageFallback />}>
      <Routes>
        <Route path="/" element={<Outlet />}>
          <Route index element={<App />} />
          <Route path="documents" element={<DocumentsPage />} />
          <Route path="documents/:docId" element={<DocumentPage />} />
          <Route path="login" element={<LoginPage />} />
          <Route element={<RequireAuth />}>
            <Route path="chat" element={<ChatPage />} />
          </Route>
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </Suspense>
  );
}
