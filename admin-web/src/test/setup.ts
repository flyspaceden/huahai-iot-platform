import '@testing-library/jest-dom/vitest'
import { afterEach } from 'vitest'
import { forgetLists } from '../design/useListView'

// 列表会记住离开前的条件和页码；每条用例都从头开始
afterEach(forgetLists)
