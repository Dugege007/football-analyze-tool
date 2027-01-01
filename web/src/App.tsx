import { ConfigProvider, Layout, Menu, Spin, Typography, theme } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import {
  BrowserRouter,
  Link,
  Navigate,
  Route,
  Routes,
  useLocation,
} from 'react-router-dom'
import MatchListPage from './pages/MatchListPage'
import MatchDetailPage from './pages/MatchDetailPage'
import BankrollCalcPage from './pages/BankrollCalcPage'
import SettingsPage from './pages/SettingsPage'
import SchemeFactoryPage from './pages/SchemeFactoryPage'
import ValidatePage from './pages/ValidatePage'
import ComparePage from './pages/ComparePage'
import dayjs from 'dayjs'
import { Suspense, lazy } from 'react'
import 'dayjs/locale/zh-cn'

dayjs.locale('zh-cn')

// 数据表页依赖 AG Grid，按需加载，避免拖慢其它页面
const SheetPage = lazy(() => import('./pages/SheetPage'))
const ForecastLab = lazy(() => import('./forecast/Lab'))

const { Header, Content, Footer } = Layout
const { Text } = Typography

function navKey(pathname: string): string {
  if (pathname.startsWith('/bankroll')) return 'bankroll'
  if (pathname.startsWith('/settings')) return 'settings'
  if (pathname.startsWith('/schemes')) return 'schemes'
  if (pathname.startsWith('/validate')) return 'validate'
  if (pathname.startsWith('/compare')) return 'compare'
  if (pathname === '/forecast-lab') return 'forecast-lab'
  if (pathname.startsWith('/sheet')) return 'sheet'
  if (pathname.startsWith('/matches')) return 'matches'
  return 'matches'
}

function AppShell() {
  const location = useLocation()
  const selected = navKey(location.pathname)
  const labMatch = new URLSearchParams(location.search).get('match') || undefined
  // 数据表锁在一屏里：页脚回到文档流，表格用内容区剩余高度，不再猜顶栏和筛选行有多高。
  const sheetFill = location.pathname.startsWith('/sheet')

  return (
    <Layout
      style={{
        minHeight: '100vh',
        background: '#f5f7fb',
        ...(sheetFill ? { height: '100vh', overflow: 'hidden' } : {}),
      }}
    >
      <Header
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 16,
          background: '#001529',
          padding: '0 16px',
        }}
      >
        <Text style={{ color: '#fff', fontSize: 16, fontWeight: 600, whiteSpace: 'nowrap' }}>
          比赛分析工具
        </Text>
        <Menu
          theme="dark"
          mode="horizontal"
          selectedKeys={[selected]}
          style={{ flex: 1, minWidth: 0, background: 'transparent' }}
          items={[
            { key: 'matches', label: <Link to="/">赛程</Link> },
            { key: 'sheet', label: <Link to="/sheet">数据表</Link> },
            { key: 'bankroll', label: <Link to="/bankroll">份数</Link> },
            { key: 'schemes', label: <Link to="/schemes">方案</Link> },
            { key: 'validate', label: <Link to="/validate">验证</Link> },
            { key: 'compare', label: <Link to="/compare">对比</Link> },
            { key: 'forecast-lab', label: <Link to="/forecast-lab">预测工作台</Link> },
            { key: 'settings', label: <Link to="/settings">设置</Link> },
          ]}
        />
      </Header>
      <Content
        style={{
          // 数据表底边只留 8px，页脚紧接在内容区下面。其他页仍留出固定页脚的占位。
          padding: selected === 'forecast-lab' ? '20px clamp(10px, 2.2vw, 26px) var(--site-footer-offset)' : sheetFill ? '24px 24px 8px' : '24px 24px var(--site-footer-offset)',
          // 赛程页展开五个预测方向列后需要更宽的版面，其他页面保持 1100 像素。
          maxWidth: selected === 'forecast-lab' ? 1260 : location.pathname.startsWith('/sheet') ? 'none' : location.pathname === '/' ? 1560 : 1100,
          width: '100%',
          margin: '0 auto',
          ...(sheetFill
            ? { flex: '1 1 auto', minHeight: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden' }
            : {}),
        }}
      >
        <Routes>
          <Route path="/" element={<MatchListPage />} />
          <Route path="/matches/:id" element={<MatchDetailPage />} />
          <Route path="/predictions" element={<Navigate to="/" replace />} />
          <Route path="/predictions/*" element={<Navigate to="/" replace />} />
          <Route path="/bankroll" element={<BankrollCalcPage />} />
          <Route path="/schemes" element={<SchemeFactoryPage />} />
          <Route path="/validate" element={<ValidatePage />} />
          <Route path="/compare" element={<ComparePage />} />
          <Route
            path="/sheet"
            element={
              <Suspense fallback={<Spin style={{ display: 'block', margin: 80 }} />}>
                <SheetPage />
              </Suspense>
            }
          />
          <Route path="/forecast-lab" element={
            <Suspense fallback={<Spin style={{ display: 'block', margin: 80 }} />}>
              <ForecastLab key={labMatch} wanted={labMatch} />
            </Suspense>
          } />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Content>
      <Footer
        className="site-disclaimer"
        style={{
          margin: 0,
          padding: '8px 16px',
          background: '#fff',
          borderTop: '1px solid #e6e8ee',
          color: 'rgba(0, 0, 0, 0.65)',
          fontSize: 12,
          lineHeight: 1.55,
          textAlign: 'center',
          // 数据表页页脚在文档流底部，高度随文案变化；其他页继续固定在视口底部。
          ...(sheetFill
            ? { position: 'static', flex: '0 0 auto' }
            : { position: 'fixed', left: 0, right: 0, bottom: 0, zIndex: 100 }),
        }}
      >
        本站基于公开网络数据做足球比赛分析与展示，仅供个人学习与研究，不构成任何投注建议。
        <br />
        请理性看球；如需参与中国体育彩票竞彩，请前往官方线下门店。
      </Footer>
    </Layout>
  )
}

export default function App() {
  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: theme.defaultAlgorithm,
        token: {
          colorPrimary: '#1677ff',
          borderRadius: 8,
          fontFamily:
            '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
        },
      }}
    >
      <BrowserRouter>
        <AppShell />
      </BrowserRouter>
    </ConfigProvider>
  )
}
