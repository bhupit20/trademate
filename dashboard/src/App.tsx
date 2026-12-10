import { Navigate, Outlet, Route, Routes } from "react-router-dom";

import { useAuth } from "./auth";
import { BotProvider } from "./bot";
import { Assets } from "./pages/Assets";
import { History } from "./pages/History";
import { Login } from "./pages/Login";
import { Markets } from "./pages/Markets";
import { Orders } from "./pages/Orders";
import { Overview } from "./pages/Overview";
import { Positions } from "./pages/Positions";
import { Risk } from "./pages/Risk";
import { Signals } from "./pages/Signals";
import { Shell } from "./shell";

function RequireAuth() {
  const auth = useAuth();
  if (!auth.ready) return <div className="boot" />;
  if (!auth.username) return <Navigate to="/login" replace />;
  return (
    <BotProvider>
      <Outlet />
    </BotProvider>
  );
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<RequireAuth />}>
        <Route element={<Shell />}>
          <Route index element={<Overview />} />
          <Route path="assets" element={<Assets />} />
          <Route path="positions" element={<Positions />} />
          <Route path="orders" element={<Orders />} />
          <Route path="history" element={<History />} />
          <Route path="markets" element={<Markets />} />
          <Route path="risk" element={<Risk />} />
          <Route path="signals" element={<Signals />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
