import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import App from './App'

it('演示登录页可切换到微信扫码并显示二维码，再回到账号密码', async () => {
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: '微信扫码登录' }))
  expect(await screen.findByAltText('登录二维码')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '账号密码登录' }))
  expect(await screen.findByRole('button', { name: '登录并进入' })).toBeInTheDocument()
})
