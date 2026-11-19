// 公司级新页面的页面网格 .board 不能只定义在塘总览的样式里：直达预警列表 / 提醒设置时塘总览样式不会加载，页面就没有间距。
import { readFileSync } from 'node:fs'

const pages = ['src/alerts/AlertList.tsx', 'src/alerts/AlertSettings.tsx', 'src/pondBoard/PondBoardWorkspace.tsx', 'src/deviceBoard/DeviceBoardWorkspace.tsx', 'src/peopleBoard/PeopleWorkspace.tsx']

it('每个用 .board 的页面都自己引入 board.css', () => {
  for (const page of pages) {
    const source = readFileSync(page, 'utf8')
    expect(source, page).toContain('className="board')
    expect(source, page).toMatch(/import '\.\.\/board\.css'/)
  }
})

it('.board 的网格与间距定义在 board.css，塘总览样式里不再重复定义', () => {
  expect(readFileSync('src/board.css', 'utf8')).toMatch(/\.board \{[^}]*display: grid;[^}]*gap: var\(--sp-16\)/)
  expect(readFileSync('src/pondBoard/pondBoard.css', 'utf8')).not.toMatch(/^\.board \{/m)
})
