"""Trusted task-specific behavior observations, executed only by the acceptance host."""
import json
import math
import os


def normalize(value):
    if hasattr(value,'tolist'):value=value.tolist()
    elif hasattr(value,'item'):value=value.item()
    if isinstance(value,float) and not math.isfinite(value):return 'NaN' if math.isnan(value) else '+Infinity' if value>0 else '-Infinity'
    if isinstance(value,dict):return {str(key):normalize(item) for key,item in value.items()}
    if isinstance(value,(tuple,list)):return [normalize(item) for item in value]
    return value


def distribution():
    import pandas as pd
    from quantstats.stats import distribution as calculate
    datasets=[(['2023-12-31','2024-01-01','2024-03-31','2024-04-01'],[.05,.1,-.2,.3]),
              (['2024-01-31','2024-02-01','2024-02-29','2024-12-31'],[.1,.2,-.1,0]),
              (['2022-06-15','2022-07-01','2023-01-01','2023-06-30'],[-.04,0,.12,-.08])]
    output={}
    for index,(dates,values) in enumerate(datasets):
        for compounded in (False,True):
            series=pd.Series(values,index=pd.to_datetime(dates));original=series.copy()
            result=calculate(series,compounded=compounded,prepare_returns=False)
            pd.testing.assert_series_equal(series,original)
            output[f'calendar-{index}-compounded-{compounded}']={key:normalize(result[key]) for key in ('Daily','Weekly','Monthly','Quarterly','Yearly')}
    return output


def vpt():
    import pandas as pd
    from ta.volume import VolumePriceTrendIndicator
    datasets=[([10.,None,12.,6.],[100.]*4,False),([None,20.,10.,None,None,15.],[7.,5.,20.,3.,11.,4.],True),
              ([10.,11.,9.,12.],[3.,4.,5.,6.],False),([None,10.,None,12.,None],[1.,2.,3.,4.,5.],False),
              ([15.,12.,18.,18.],[5.,0.,7.,9.],True)]
    output={}
    for number,(prices,volumes,drop) in enumerate(datasets):
        for date_index in (False,True):
            index=pd.date_range('2020-01-01',periods=len(prices)) if date_index else pd.Index([f'row-{i}' for i in range(len(prices))])
            price=pd.Series(prices,index=index);volume=pd.Series(volumes,index=index);original=price.copy()
            result=VolumePriceTrendIndicator(price,volume,dropnans=drop).volume_price_trend()
            pd.testing.assert_series_equal(price,original)
            output[f'vpt-{number}-dates-{date_index}']={'index':[str(item) for item in result.index],
                'name':result.name,'dtype':str(result.dtype),'values':normalize(result.tolist()),'input_unchanged':True}
    return output


def labels():
    from catalog import release_label
    values=('next-release','1.0.alpha1','v2.0','01.2','1.0.final','2.0+local')
    output={value:release_label(value) for value in values}
    assert all(output[value]==value for value in values),'Labels must be preserved exactly'
    return output


def versions():
    from catalog import is_public_version
    valid=('1.0a1','1!2.0','2.0+local','v1.0');invalid=('release-next','hello','','one.two')
    output={value:is_public_version(value) for value in (*valid,*invalid)}
    assert all(output[value] is True for value in valid) and all(output[value] is False for value in invalid)
    return output


kind=os.environ['MIGRATION_CONTRACT_KIND']
function={'distribution':distribution,'vpt':vpt,'labels':labels,'versions':versions}[kind]
print('TASK_CONTRACT_RESULT '+json.dumps(normalize(function()),sort_keys=True,allow_nan=False,separators=(',',':')))
