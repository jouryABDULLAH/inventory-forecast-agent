import pandas as pd
import pytest

from ui.dashboard import build_dashboard
from src.domain.stock_balance import find_stock_imbalances
from src.domain.inventory import calculate_stock_coverage, find_slow_moving_items


@pytest.fixture
def frames():
    tx = pd.DataFrame({'datetime': pd.to_datetime(['2026-09-01','2026-09-10'], utc=True),
                       'branch':['Riyadh','Riyadh'], 'sku':['X','X'],
                       'product_name':['Milk','Milk'], 'quantity':[10.,10.]})
    stock = pd.DataFrame([['Riyadh','X',10.,0.,0.],['Jeddah','X',80.,0.,0.]],
                         columns=['branch','sku','current_stock','reserved_qty','incoming_qty'])
    return tx, stock


def test_dashboard_matches_agent_domain_and_does_not_mutate(frames):
    tx, stock = frames
    before = stock.copy(deep=True)
    for branch in (None,'Riyadh'):
        result = build_dashboard(tx,stock,[],[],[],branch_id=branch)
        assessment = find_stock_imbalances(tx,stock,14,branch_id=branch)
        assert result['kpis']['deficits'] == sum(r['status']=='deficit' for r in assessment['imbalances'])
        assert result['kpis']['slow_moving'] == find_slow_moving_items(tx,stock,branch_id=branch)['slow_moving_count']
        for row in result['rows']:
            assert row['future_coverage_days'] == calculate_stock_coverage(tx,stock,row['branch'],row['sku'])['future_coverage_days']
        assert result['filters_used']['start_date']=='2026-09-01'
    pd.testing.assert_frame_equal(stock,before)


def test_incoming_removes_deficit_but_does_not_create_slow_moving(frames):
    tx, stock = frames
    stock.loc[0,'incoming_qty']=1000
    result=build_dashboard(tx,stock,[],[],[],branch_id='Riyadh')
    assert result['kpis']['deficits']==0
    assert result['rows'][0]['movement_status'] is None
    assert result['rows'][0]['future_coverage_days']>60


def test_invalid_period_rejected(frames):
    with pytest.raises(ValueError):
        build_dashboard(*frames,[],[],[],end_date='2026-09-20')


def test_shipments_filtered_by_destination_and_status(frames):
    orders=[{'branch':'Riyadh','sku':'X','quantity':20,'status':'in_transit'},
            {'branch':'Riyadh','sku':'X','quantity':90,'status':'received'}]
    transfers=[{'from_branch':'Jeddah','to_branch':'Riyadh','sku':'X','quantity':5,'status':'pending'}]
    result=build_dashboard(*frames,[],orders,transfers,branch_id='Riyadh')
    assert result['kpis']['incoming']==25
    assert len(result['shipments'])==3
    assert build_dashboard(*frames,[],orders,transfers,branch_id='Jeddah')['kpis']['incoming']==0

