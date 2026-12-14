import { lazy, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import '@fontsource-variable/dm-sans'
import './styles.css'
import { App } from './App'

const DevLab = lazy(() => import('./dev/DevLab'))
const DevWorkbench = lazy(() => import('./dev2/DevWorkbench'))

createRoot(document.getElementById('root')!).render(
  <BrowserRouter>
    <Routes>
      <Route path="/dev2" element={
        <Suspense fallback={<main className="app-status" role="status">Loading the backend lab…</main>}><DevWorkbench /></Suspense>
      } />
      <Route path="/dev" element={
        <Suspense fallback={<main className="app-status" role="status">Loading the developer lab…</main>}><DevLab /></Suspense>
      } />
      <Route path="*" element={<App />} />
    </Routes>
  </BrowserRouter>,
)
