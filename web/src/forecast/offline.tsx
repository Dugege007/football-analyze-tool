import { createRoot } from 'react-dom/client'
import Lab from './Lab'

const initial = document.getElementById('forecast-report')?.textContent ?? ''
createRoot(document.getElementById('root')!).render(<Lab initial={initial}/>)
