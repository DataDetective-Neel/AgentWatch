import type {} from 'vitest/jsdom'
import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach } from 'vitest'

// The Node global can shadow JSDOM's origin-scoped browser storage.
Object.defineProperty(window, 'localStorage', { configurable: true, value: jsdom.window.localStorage })

afterEach(cleanup)
