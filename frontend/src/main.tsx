import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter } from 'react-router'
import '@fontsource-variable/inter'
import './styles.css'
import { App } from './App'
import { SessionProvider } from './api'

const queryClient = new QueryClient()

createRoot(document.getElementById('root')!).render(<StrictMode><QueryClientProvider client={queryClient}>
  <BrowserRouter><SessionProvider><App /></SessionProvider></BrowserRouter>
</QueryClientProvider></StrictMode>)
