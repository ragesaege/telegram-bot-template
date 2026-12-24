/** Страница оплаты: своя сборка, чтобы покупатель не загружал всю панель. */

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { PayApp } from '@/pay/PayApp'
import '@/shared/ui/tokens.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <PayApp />
  </StrictMode>,
)
