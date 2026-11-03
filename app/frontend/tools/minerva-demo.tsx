/** Test-only composition of the shipped public components. No biomedical claims or model calls. */
import { useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { SearchBox } from '../src/components/SearchBox';
import { EntityCard } from '../src/components/EntityCard';
import { EvidenceDrawer } from '../src/components/EvidenceDrawer';
import { PublicBoundary } from '../src/PublicBoundary';
import { api } from '../src/lib/api.public';
import type { EgoPayload, EntityCardPayload, RawLink } from '../src/lib/api';
import '../src/public.css';

type Card = NonNullable<EntityCardPayload['cards']>[number];
const EXPECTED_FIXTURE_CURIE = 'NCBITaxon:1';
function Demonstration() {
  const [identity, setIdentity] = useState<Card | null>(null);
  const [neighborhood, setNeighborhood] = useState<EgoPayload | null>(null);
  const [link, setLink] = useState<RawLink | null>(null);
  const [error, setError] = useState('');
  const selection = useRef(0);
  async function select(name: string) {
    const current = ++selection.current;
    setIdentity(null); setNeighborhood(null); setLink(null); setError('');
    try {
      const result = await api.entity(api.viewId(name));
      if (current !== selection.current) return;
      const card = result.cards?.[0];
      if (!result.found || result.ambiguous || result.cards?.length !== 1 || !card
          || card.grounding !== EXPECTED_FIXTURE_CURIE || !card.classes.includes('Microbe')) {
        setError('Identity could not be verified. No neighborhood was requested.');
        return;
      }
      setIdentity(card);
    } catch { if (current === selection.current) setError('Identity could not be verified.'); }
  }
  async function load() {
    if (!identity) return;
    const current = selection.current;
    try {
      const graph = await api.ego([identity.name], 1, 1, 30);
      if (current === selection.current) setNeighborhood(graph);
    } catch { if (current === selection.current) setError('Neighborhood is unavailable.'); }
  }
  return <main style={{ minHeight: '100vh', position: 'relative', padding: 24 }}>
    <section style={{ maxWidth: 680 }}>
      <h1>Synthetic MINERVA integration demonstration</h1>
      <p>Existing three-node test fixture only. Names, identifiers and quotations are test values,
        not biological findings. Search for “microbe”; this example requires {EXPECTED_FIXTURE_CURIE}.</p>
      <SearchBox placeholder="Search fixture entities" visible={new Set(['microbe', 'butyrate', 'GENE'])}
        onPick={name => { void select(name); }} />
      {error && <p role="alert">{error}</p>}
      {identity && <section style={{ marginTop: 20 }}>
        <p>Verified fixture identity: {identity.grounding}</p>
        <EntityCard curie={identity.grounding} />
      </section>}
      <button className="btn" disabled={!identity} style={{ marginTop: 16 }} onClick={() => { void load(); }}>
        Load verified neighborhood
      </button>
      {neighborhood && <section style={{ marginTop: 16 }}>
        <p>Bounded neighborhood: {neighborhood.meta.truncated ? 'truncated' : 'not truncated'}.
          Unresolved seeds: {neighborhood.meta.unresolved.join(', ') || 'none'}.</p>
        {neighborhood.links.map((edge, i) => <button className="btn" key={i} onClick={() => setLink(edge)}>
          Inspect {String(edge.source)} {edge.edge_type} {String(edge.target)}
        </button>)}
      </section>}
    </section>
    <EvidenceDrawer link={link} onClose={() => setLink(null)}
      lookup={id => neighborhood?.nodes.find(node => node.id === id)} />
  </main>;
}
createRoot(document.getElementById('root')!).render(<PublicBoundary><Demonstration /></PublicBoundary>);
